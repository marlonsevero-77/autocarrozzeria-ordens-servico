"""Testes das melhorias pós-entrega: botão de WhatsApp e busca por placa."""

from urllib.parse import unquote

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from oficina.models import Cliente, Etapa, OrdemServico

from .fabricas import criar_ordem, criar_usuario, criar_veiculo


class TelefoneWhatsappTests(TestCase):
    def numero(self, telefone):
        return Cliente(nome="Teste", telefone=telefone).telefone_whatsapp

    def test_formatos_aceitos(self):
        self.assertEqual(self.numero("+39 333 123 4567"), "393331234567")
        self.assertEqual(self.numero("0039 333 123 4567"), "393331234567")
        self.assertEqual(self.numero("333 1234567"), "393331234567")  # sem código: assume Itália
        self.assertEqual(self.numero("+55 (11) 91234-5678"), "5511912345678")

    def test_numero_invalido_nao_gera_link(self):
        self.assertEqual(self.numero("123"), "")
        self.assertEqual(self.numero(""), "")


class BotaoWhatsappTests(TestCase):
    def setUp(self):
        self.usuario = criar_usuario()
        self.client.force_login(self.usuario)

    def test_cartao_tem_link_com_mensagem_para_o_cliente(self):
        ordem = criar_ordem(self.usuario)
        Cliente.objects.filter(pk=ordem.veiculo.cliente_id).update(telefone="+39 333 123 4567")
        resposta = self.client.get(reverse("oficina:painel"))
        self.assertContains(resposta, "https://wa.me/393331234567?text=")
        self.assertContains(resposta, 'rel="noopener noreferrer"')
        self.assertContains(resposta, "Enviar mensagem no WhatsApp para Marco Bianchi")
        ordem.refresh_from_db()
        self.assertIn("Fiat Panda (targa AB123CD)", unquote(ordem.link_whatsapp))

    def test_sem_telefone_valido_o_botao_nao_aparece(self):
        ordem = criar_ordem(self.usuario)
        Cliente.objects.filter(pk=ordem.veiculo.cliente_id).update(telefone="123")
        resposta = self.client.get(reverse("oficina:painel"))
        self.assertNotContains(resposta, "wa.me/")


class BuscaPorPlacaTests(TestCase):
    def setUp(self):
        self.usuario = criar_usuario()
        self.client.force_login(self.usuario)
        self.panda = criar_ordem(self.usuario, veiculo=criar_veiculo("AB123CD", "Marco Bianchi"))
        self.punto = criar_ordem(self.usuario, veiculo=criar_veiculo("KL678MN", "Elena Russo"))

    def buscar(self, termo):
        return self.client.get(reverse("oficina:painel"), {"placa": termo})

    def test_busca_parcial_ignora_maiusculas_e_espacos(self):
        resposta = self.buscar("ab 12")
        self.assertContains(resposta, "AB123CD")
        self.assertNotContains(resposta, "KL678MN")
        self.assertContains(resposta, "1 carro em andamento com a placa")

    def test_busca_mostra_ordens_ja_entregues(self):
        ultima = Etapa.objects.order_by("-sequencia").first()
        OrdemServico.objects.filter(pk=self.punto.pk).update(
            status=OrdemServico.Status.ENTREGUE, data_entrega=timezone.localdate(), etapa_atual=ultima
        )
        resposta = self.buscar("KL678")
        self.assertContains(resposta, "Ordens já entregues com a placa")
        self.assertContains(resposta, "Elena Russo")

    def test_sem_resultados_mostra_aviso(self):
        resposta = self.buscar("ZZ999")
        self.assertContains(resposta, "Nenhuma ordem encontrada")

    def test_entrada_maliciosa_e_recusada_e_exibida_escapada(self):
        resposta = self.buscar("<script>")
        self.assertContains(resposta, "Placa inválida para busca")
        self.assertNotContains(resposta, "<script>")
        resposta = self.buscar("A' OR 1=1")
        self.assertContains(resposta, "Placa inválida para busca")

    def test_busca_exige_login(self):
        self.client.logout()
        self.assertEqual(self.buscar("AB").status_code, 302)

    def test_painel_sem_busca_continua_com_numero_fixo_de_consultas(self):
        with self.assertNumQueries(4):
            self.client.get(reverse("oficina:painel"))
