"""Modelo de dados do MVP (EP2 – Entidades e atributos principais)."""

import re
from datetime import date
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

PADRAO_PLACA = re.compile(r"^[A-Z0-9]{1,10}$")
# Código do país usado quando o telefone do cliente é salvo sem ele (oficina na Itália).
CODIGO_PAIS_PADRAO = "39"
DIAS_ALERTA_PRAZO = 2
LIMITE_DESCRICAO = 500


def normalizar_placa(valor: str) -> str:
    """Remove espaços e hífens e converte para maiúsculas (evita duplicidades)."""
    return re.sub(r"[\s\-]", "", valor or "").upper()


def validar_placa(valor: str) -> None:
    if not PADRAO_PLACA.match(valor or ""):
        raise ValidationError(
            "Placa inválida: use apenas letras e números, com até 10 caracteres.",
            code="placa_invalida",
        )


class Etapa(models.Model):
    """Etapas do processo da oficina, editáveis pelo Django Admin."""

    nome = models.CharField(max_length=60, unique=True)
    sequencia = models.PositiveSmallIntegerField(unique=True, validators=[MinValueValidator(1)])
    responsavel = models.CharField(max_length=100)
    ativa = models.BooleanField(default=True)

    class Meta:
        ordering = ["sequencia"]
        verbose_name = "etapa"
        verbose_name_plural = "etapas"

    def __str__(self) -> str:
        return f"{self.sequencia}. {self.nome}"

    def proxima(self):
        return Etapa.objects.filter(ativa=True, sequencia__gt=self.sequencia).order_by("sequencia").first()

    @classmethod
    def primeira(cls):
        return cls.objects.filter(ativa=True).order_by("sequencia").first()


class Cliente(models.Model):
    nome = models.CharField(max_length=100)
    telefone = models.CharField(max_length=20)
    email = models.EmailField(blank=True)
    data_cadastro = models.DateField(auto_now_add=True)

    class Meta:
        ordering = ["nome"]

    def __str__(self) -> str:
        return self.nome

    @property
    def telefone_whatsapp(self) -> str:
        """Telefone no formato internacional usado pelo WhatsApp (só dígitos).

        Aceita "+39 333 123 4567", "0039 333..." ou "333 1234567" (assume o código
        do país padrão). Retorna vazio se o número não parecer válido.
        """
        bruto = (self.telefone or "").strip()
        digitos = re.sub(r"\D", "", bruto)
        if bruto.startswith("00"):
            digitos = digitos[2:]
        elif not bruto.startswith("+") and len(digitos) <= 10:
            digitos = CODIGO_PAIS_PADRAO + digitos
        return digitos if 8 <= len(digitos) <= 15 else ""


class Veiculo(models.Model):
    placa = models.CharField(max_length=10, unique=True, validators=[validar_placa])
    marca = models.CharField(max_length=40)
    modelo = models.CharField(max_length=60)
    cor = models.CharField(max_length=30)
    ano = models.PositiveSmallIntegerField(null=True, blank=True)
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="veiculos")

    class Meta:
        ordering = ["placa"]
        verbose_name = "veículo"
        verbose_name_plural = "veículos"

    def __str__(self) -> str:
        return f"{self.marca} {self.modelo} – {self.placa}"

    def clean(self):
        self.placa = normalizar_placa(self.placa)
        if self.ano is not None:
            limite = timezone.localdate().year + 1
            if not 1950 <= self.ano <= limite:
                raise ValidationError({"ano": f"Ano inválido: informe um ano entre 1950 e {limite}."})

    def save(self, *args, **kwargs):
        self.placa = normalizar_placa(self.placa)
        super().save(*args, **kwargs)


class OrdemServico(models.Model):
    class TipoAtendimento(models.TextChoices):
        PARTICULAR = "particular", "Particular"
        SEGURO = "seguro", "Seguro"
        TERCEIROS = "terceiros", "Terceiros"

    class Status(models.TextChoices):
        EM_ANDAMENTO = "em_andamento", "Em andamento"
        ENTREGUE = "entregue", "Entregue"

    veiculo = models.ForeignKey(Veiculo, on_delete=models.PROTECT, related_name="ordens")
    tipo_atendimento = models.CharField(max_length=12, choices=TipoAtendimento.choices)
    descricao_servico = models.TextField(validators=[MaxLengthValidator(LIMITE_DESCRICAO)])
    data_entrada = models.DateField(default=timezone.localdate)
    prazo_estimado = models.DateField()
    etapa_atual = models.ForeignKey(Etapa, on_delete=models.PROTECT, related_name="ordens")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.EM_ANDAMENTO, db_index=True)
    data_entrega = models.DateField(null=True, blank=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="ordens_criadas")
    data_atualizacao = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["prazo_estimado", "id"]
        verbose_name = "ordem de serviço"
        verbose_name_plural = "ordens de serviço"
        constraints = [
            models.UniqueConstraint(
                fields=["veiculo"],
                condition=Q(status="em_andamento"),
                name="uma_ordem_em_andamento_por_veiculo",
                violation_error_message="Este veículo já possui uma ordem de serviço em andamento.",
            ),
            models.CheckConstraint(
                condition=Q(prazo_estimado__gte=models.F("data_entrada")),
                name="prazo_nao_anterior_a_entrada",
                violation_error_message="O prazo não pode ser anterior à data de entrada.",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status="em_andamento", data_entrega__isnull=True)
                    | Q(status="entregue", data_entrega__isnull=False)
                ),
                name="data_entrega_coerente_com_status",
            ),
        ]

    def __str__(self) -> str:
        return f"Ordem #{self.pk} – {self.veiculo}"

    @property
    def link_whatsapp(self) -> str:
        """Link do WhatsApp com uma mensagem inicial para o cliente (melhoria pós-entrega).

        A mensagem é só um ponto de partida: a pessoa revisa e completa antes de enviar.
        """
        numero = self.veiculo.cliente.telefone_whatsapp
        if not numero:
            return ""
        mensagem = (
            f"Buongiorno {self.veiculo.cliente.nome}, la contattiamo dalla AutoCarrozzeria Di Girolamo "
            f"riguardo alla sua {self.veiculo.marca} {self.veiculo.modelo} (targa {self.veiculo.placa})."
        )
        return f"https://wa.me/{numero}?text={quote(mensagem)}"

    @property
    def entregue(self) -> bool:
        return self.status == self.Status.ENTREGUE

    def situacao_prazo(self, hoje: date | None = None) -> str | None:
        """Retorna 'atrasado', 'perto' ou None (RF05)."""
        if self.entregue:
            return None
        hoje = hoje or timezone.localdate()
        if hoje > self.prazo_estimado:
            return "atrasado"
        if (self.prazo_estimado - hoje).days <= DIAS_ALERTA_PRAZO:
            return "perto"
        return None

    def dias_atraso(self, hoje: date | None = None) -> int:
        hoje = hoje or timezone.localdate()
        return max((hoje - self.prazo_estimado).days, 0)

    @property
    def proxima_etapa(self):
        return None if self.entregue else self.etapa_atual.proxima()

    @transaction.atomic
    def avancar_etapa(self, usuario) -> "HistoricoEtapa":
        """Avança para a próxima etapa ou marca como entregue (RF03).

        Cada chamada gera exatamente um registro no histórico.
        """
        ordem = OrdemServico.objects.select_for_update().get(pk=self.pk)
        if ordem.entregue:
            raise ValidationError("Esta ordem já foi entregue e não pode mudar de etapa.")
        anterior = ordem.etapa_atual
        proxima = anterior.proxima()
        if proxima is None:
            ordem.status = self.Status.ENTREGUE
            ordem.data_entrega = timezone.localdate()
        else:
            ordem.etapa_atual = proxima
        ordem.save()
        registro = HistoricoEtapa.objects.create(
            ordem=ordem, etapa_anterior=anterior, etapa_nova=proxima, usuario=usuario
        )
        self.refresh_from_db()
        return registro

    def ultimo_avanco_desfazivel(self):
        """Retorna o último registro do histórico se ele for um avanço que pode ser desfeito.

        Só pode ser desfeito um avanço entre etapas (não a abertura, não a entrega)
        que seja o registro mais recente da ordem e que ainda não tenha sido corrigido.
        """
        if self.entregue:
            return None
        ultimo = self.historico.order_by("-data_hora", "-id").first()
        if (
            ultimo is None
            or ultimo.correcao
            or ultimo.etapa_anterior_id is None
            or ultimo.etapa_nova_id != self.etapa_atual_id
        ):
            return None
        return ultimo

    @transaction.atomic
    def desfazer_ultimo_avanco(self, usuario) -> "HistoricoEtapa":
        """Volta a ordem para a etapa anterior ao último avanço (ajuste da validação).

        A correção não apaga o histórico: gera um novo registro marcado como correção.
        """
        ordem = OrdemServico.objects.select_for_update().get(pk=self.pk)
        ultimo = ordem.ultimo_avanco_desfazivel()
        if ultimo is None:
            raise ValidationError("Não há avanço recente para desfazer nesta ordem.")
        atual = ordem.etapa_atual
        ordem.etapa_atual = ultimo.etapa_anterior
        ordem.save()
        registro = HistoricoEtapa.objects.create(
            ordem=ordem, etapa_anterior=atual, etapa_nova=ultimo.etapa_anterior, usuario=usuario, correcao=True
        )
        self.refresh_from_db()
        return registro


class HistoricoEtapa(models.Model):
    """Registro imutável de cada mudança de etapa.

    etapa_nova vazia significa que a ordem foi marcada como entregue.
    """

    ordem = models.ForeignKey(OrdemServico, on_delete=models.PROTECT, related_name="historico")
    etapa_anterior = models.ForeignKey(
        Etapa, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    etapa_nova = models.ForeignKey(Etapa, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    data_hora = models.DateTimeField(auto_now_add=True)
    correcao = models.BooleanField(
        "correção", default=False, help_text="Indica que o registro desfez um avanço feito por engano."
    )

    class Meta:
        ordering = ["data_hora", "id"]
        verbose_name = "histórico de etapa"
        verbose_name_plural = "histórico de etapas"
        constraints = [
            models.CheckConstraint(
                condition=~Q(etapa_anterior=models.F("etapa_nova")),
                name="etapa_nova_diferente_da_anterior",
            ),
            models.CheckConstraint(
                condition=Q(etapa_anterior__isnull=False) | Q(etapa_nova__isnull=False),
                name="historico_com_alguma_etapa",
            ),
        ]

    def __str__(self) -> str:
        de = self.etapa_anterior.nome if self.etapa_anterior else "Abertura"
        para = self.etapa_nova.nome if self.etapa_nova else "Entregue"
        sufixo = " (correção)" if self.correcao else ""
        return f"{self.ordem_id}: {de} → {para}{sufixo}"
