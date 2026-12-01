import json
from decimal import Decimal
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.catalog.models import Category, Component

from .intent import ASK_BUDGET, INTRO, REDIRECT, Budget, is_full_build, parse_budget
from .models import ChatMessage, ChatSession
from .selection import select_builds
from .services import GigaChatError, GigaChatService


def completion(content, finish_reason="stop"):
    return Mock(
        ok=True,
        json=Mock(
            return_value={
                "choices": [
                    {
                        "finish_reason": finish_reason,
                        "message": {"content": content},
                    }
                ]
            }
        ),
    )


class AssistantTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.cpu = Component.objects.create(
            category=Category.PROCESSORS,
            name="Ryzen 5",
            product_code="cpu-ryzen",
            price=12000,
        )
        cls.user = get_user_model().objects.create_user(username="builder")

    @patch.object(GigaChatService, "get_token", return_value="test-token")
    @patch("apps.assistant.services.requests.post")
    def test_retries_truncated_response_and_renders_verified_build(
        self, post, get_token
    ):
        payload = json.dumps(
            {
                "buildName": "Тестовая сборка",
                "reasoning": "Подбор для пользователя.",
                "components": [
                    {"id": str(self.cpu.pk), "name": "Придуманное имя", "price": 1}
                ],
            },
            ensure_ascii=False,
        )
        post.side_effect = [
            completion('{"buildName":', finish_reason="length"),
            completion(f"Вот результат:\n```JSON\n{payload}\n```\nГотово."),
        ]
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("assistant:send"), {"message": "Подбери процессор"}
        )
        self.assertContains(response, self.cpu.name)
        self.assertNotContains(response, "Придуманное имя")
        self.assertEqual(post.call_count, 2)
        saved = ChatMessage.objects.get(role=ChatMessage.ROLE_AI)
        self.assertEqual(saved.build_json["total_price"], 12000.0)
        self.assertIn(
            "Подбери процессор",
            post.call_args.kwargs["json"]["messages"][-1]["content"],
        )

    @patch.object(GigaChatService, "get_token", return_value="test-token")
    @patch("apps.assistant.services.requests.post")
    def test_advice_without_build_is_rendered_in_chat_and_history(
        self, post, get_token
    ):
        post.return_value = completion(
            '{"components": [], "reasoning": "Проверьте сокет платы."}'
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("assistant:send"), {"message": "Что проверить у материнской платы?"}
        )
        self.assertContains(response, "Проверьте сокет платы.")
        self.assertNotContains(response, "В конфигуратор")
        saved = ChatMessage.objects.get(role=ChatMessage.ROLE_AI)
        history = self.client.get(reverse("assistant:session", args=[saved.session_id]))
        self.assertContains(history, "Проверьте сокет платы.")
        self.assertNotContains(history, "В конфигуратор")
        self.assertEqual(post.call_count, 1)

    @patch.object(GigaChatService, "get_token", return_value="test-token")
    @patch("apps.assistant.services.requests.post")
    def test_invalid_responses_stop_after_one_retry(self, post, get_token):
        post.side_effect = [
            completion("Это не JSON"),
            completion('{"components": [{"id": []}], "reasoning": "Неверный ID"}'),
        ]
        with self.assertRaisesMessage(GigaChatError, "не смог сформировать ответ"):
            GigaChatService().generate_build("Подбери процессор")
        self.assertEqual(post.call_count, 2)

    @patch.object(GigaChatService, "get_token", return_value="test-token")
    @patch("apps.assistant.services.requests.post")
    def test_non_json_http_response_becomes_service_error(self, post, get_token):
        post.return_value = Mock(
            ok=True, json=Mock(side_effect=ValueError("HTML instead of JSON"))
        )
        with self.assertRaisesMessage(GigaChatError, "некорректный ответ API"):
            GigaChatService().generate_build("Подбери процессор")
        post.assert_called_once()

    @patch.object(GigaChatService, "get_token")
    def test_local_replies_never_authorize_or_call_model(self, get_token):
        self.client.force_login(self.user)
        for message, answer in [
            ("Привет!", INTRO),
            ("Какая погода?", REDIRECT),
            ("Напиши стих про игровой ПК", REDIRECT),
            ("Собери шкаф", REDIRECT),
            ("Подбери ПК для игр", ASK_BUDGET),
        ]:
            with self.subTest(message=message):
                response = self.client.post(
                    reverse("assistant:send"), {"message": message}
                )
                self.assertContains(response, answer)
        self.assertEqual(
            ChatMessage.objects.filter(role=ChatMessage.ROLE_AI).count(), 5
        )
        get_token.assert_not_called()


class BudgetTests(SimpleTestCase):
    def test_budget_formats(self):
        for message, expected in [
            ("Игровой ПК до 100\u202f000 ₽", Budget(100000)),
            ("ПК за 90 тысяч рублей", Budget(90000)),
            ("Сборка 85–100к", Budget(100000, 85000)),
            ("Сборка от 80 до 100 тыс. руб.", Budget(100000, 80000)),
            ("Бюджет 100 000, максимум 95к", Budget(95000)),
            ("Сборка до 100 000, для игр", Budget(100000)),
            ("75,5 тыс.", Budget(75500)),
            ("ПК для 1080–1440", None),
            ("ПК от 120 тыс.", None),
            ("ПК до 1000 долларов", None),
            ("Сборка 100–80к", None),
        ]:
            with self.subTest(message=message):
                self.assertEqual(parse_budget(message), expected)
        self.assertEqual(Budget(100000, 70000).minimum, 85000)
        self.assertEqual(Budget(100000, 92000).minimum, 92000)

    def test_full_build_is_distinct_from_component_advice(self):
        self.assertTrue(is_full_build("Подбери ПК с видеокартой для игр"))
        self.assertTrue(is_full_build("ПК за 100к"))
        self.assertTrue(is_full_build("Подбери сборку с видеокартой"))
        self.assertFalse(is_full_build("Подбери видеокарту для игрового ПК"))


class FullBuildTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="full-builder")

        def part(category, code, price, **kwargs):
            return Component.objects.create(
                category=category, name=code, product_code=code, price=price, **kwargs
            )

        cls.cpu = part(
            Category.PROCESSORS,
            "CPU",
            20000,
            socket="AM5",
            cpu_cores=6,
            cpu_boost_clock_mhz=5000,
            tdp_watts=100,
        )
        cls.gpu = part(
            Category.VIDEO_CARDS,
            "GPU",
            30000,
            tdp_watts=200,
            recommended_psu_watts=650,
            gpu_vram_gb=12,
            gpu_bus_width_bit=192,
            gpu_core_clock_mhz=2500,
            specs={"Интерфейс": "PCIe 4.0"},
        )
        cls.gpu_alternative = part(
            Category.VIDEO_CARDS,
            "GPU alt",
            30500,
            tdp_watts=200,
            recommended_psu_watts=650,
            gpu_vram_gb=12,
            gpu_bus_width_bit=192,
            gpu_core_clock_mhz=2500,
            specs={"Интерфейс": "PCIe 4.0"},
        )
        cls.board = part(
            Category.MOTHERBOARDS,
            "MB",
            10000,
            socket="AM5",
            ram_type="DDR5",
            specs={
                "Форм-фактор": "Micro-ATX",
                "Портов SATA": "2",
                "Слотов PCI-E x16": "1",
            },
        )
        cls.ram = part(
            Category.RAM,
            "RAM",
            5000,
            ram_type="DDR5",
            specs={"Объем памяти": "8 ГБ х 2 шт"},
        )
        cls.ssd = part(
            Category.SSD, "500 ГБ SSD", 3000, specs={"Тип": '2.5" SATA накопитель'}
        )
        cls.case = part(
            Category.CASES,
            "Case",
            3000,
            specs={"Форм-фактор плат": "Mini-ITX, Micro-ATX"},
        )
        cls.cooler = part(
            Category.COOLERS,
            "Cooler",
            2000,
            socket="AM4, AM5",
            specs={"Тип": "кулер для процессора", "Рассеиваемая мощность": "120 Вт"},
        )
        cls.psu = part(Category.PSU, "PSU", 5000, psu_wattage=650)
        part(Category.PSU, "Weak PSU", 1000, psu_wattage=500)
        part(Category.SSD, "500 ГБ Внешний бокс", 1000, specs={"Тип": "внешний бокс"})
        part(
            Category.COOLERS,
            "Low power cooler",
            1000,
            socket="AM5",
            specs={"Тип": "кулер для процессора", "Рассеиваемая мощность": "65 Вт"},
        )
        part(
            Category.RAM,
            "RAM DDR4",
            1000,
            ram_type="DDR4",
            specs={"Объем памяти": "16 ГБ"},
        )
        part(Category.VIDEO_CARDS, "Unavailable GPU", 1000, in_stock=False)
        cls.expected_ids = {
            p.pk
            for p in (
                cls.cpu,
                cls.board,
                cls.ram,
                cls.ssd,
                cls.case,
                cls.cooler,
                cls.psu,
            )
        }

    def test_catalog_selection_checks_budget_compatibility_and_ranks_performance(self):
        q = list(Component.objects.all())
        weak_gpu = Component(
            category=Category.VIDEO_CARDS,
            name="Weak GPU",
            price=Decimal(31000),
            tdp_watts=70,
            gpu_vram_gb=2,
            gpu_bus_width_bit=64,
            gpu_core_clock_mhz=1200,
            specs={"Интерфейс": "PCIe 3.0"},
        )
        builds = select_builds([*q, weak_gpu], Budget(93000), "Игровой ПК")
        self.assertEqual(
            {p.pk for p in builds[0].parts}, self.expected_ids | {self.gpu.pk}
        )
        self.assertEqual(builds[0].balance, 100)
        self.assertEqual(builds[0].price, 78000)  # Ровно на 15 000 ниже потолка.
        self.assertEqual(select_builds(q, Budget(77999), "Игровой ПК"), [])
        self.assertEqual(select_builds(q, Budget(93501), "Игровой ПК"), [])
        self.assertEqual(select_builds(q, Budget(80000, 79000), "Игровой ПК"), [])
        self.assertEqual(
            select_builds(
                [p for p in q if p.pk != self.board.pk], Budget(93000), "Игровой ПК"
            ),
            [],
        )

    @patch.object(GigaChatService, "get_token", return_value="test-token")
    @patch("apps.assistant.services.requests.post")
    def test_full_build_accepts_only_candidate_id_and_contains_real_price(
        self, post, get_token
    ):
        post.return_value = completion(
            '{"candidate": 2, "price": 1, "components": [{"id": 999}]}'
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("assistant:send"), {"message": "Игровой ПК до 80 000 ₽"}
        )
        self.assertContains(response, "GPU alt")
        self.assertContains(response, "100%")
        saved = ChatMessage.objects.get(role=ChatMessage.ROLE_AI).build_json
        self.assertEqual(saved["total_price"], 78500)
        self.assertEqual(
            {p["id"] for p in saved["components"]},
            self.expected_ids | {self.gpu_alternative.pk},
        )
        post.assert_called_once()

    @patch.object(
        GigaChatService, "get_token", side_effect=GigaChatError("API unavailable")
    )
    def test_unavailable_api_uses_best_candidate_and_budget_followup_keeps_task(
        self, get_token
    ):
        self.client.force_login(self.user)
        send = reverse("assistant:send")
        self.assertContains(
            self.client.post(send, {"message": "Игровой ПК для игр"}), ASK_BUDGET
        )
        session = ChatSession.objects.get(user=self.user)
        result = self.client.post(
            send, {"message": "80к", "session_id": str(session.pk)}
        )
        self.assertContains(result, "100%")
        saved = (
            session.messages.filter(role=ChatMessage.ROLE_AI).latest("pk").build_json
        )
        self.assertEqual(saved["total_price"], 78000)
        get_token.assert_called_once()

    @patch.object(GigaChatService, "get_token")
    def test_impossible_budget_is_not_relaxed(self, get_token):
        response = GigaChatService().generate_build("Собери ПК до 50 тысяч рублей")
        self.assertEqual(response.components, [])
        self.assertIn("не нашёл полную сборку", response.reasoning)
        get_token.assert_not_called()
