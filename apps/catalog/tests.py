from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .models import Category, Component
from .services import balance_percent, normalized_perf_score, performance_references


class CatalogSearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.gpu = Component.objects.create(
            category=Category.VIDEO_CARDS,
            name="Видеокарта GeForce\u00a0RTX 4070",
            product_code="gpu-4070",
            price=60000,
            brand="GeForce",
        )
        cls.other_gpu = Component.objects.create(
            category=Category.VIDEO_CARDS,
            name="Radeon RX 7800 XT",
            product_code="gpu-7800",
            price=50000,
        )
        Component.objects.create(
            category=Category.PROCESSORS,
            name="Процессор Ryzen",
            product_code="cpu-ryzen",
            price=20000,
        )

    def test_search_normalizes_case_whitespace_and_invisible_characters(self):
        url = reverse("catalog:feed", args=[Category.VIDEO_CARDS])
        response = self.client.get(
            url, {"q": "\ufeff \u200bвИДЕОКАРТА  geforce RTX\u202f4070\u200e\u00a0"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["page_obj"]), [self.gpu])
        brand = next(
            block
            for block in response.context["filter_blocks"]
            if block["key"] == "brand"
        )
        self.assertEqual(brand["options"], [("GeForce", 1)])

    def test_empty_query_restores_selected_category(self):
        url = reverse("catalog:feed", args=[Category.VIDEO_CARDS])
        for query in ("", "\u200b \ufeff\u00a0"):
            with self.subTest(query=query):
                response = self.client.get(url, {"q": query})
                self.assertEqual(response.context["category"], Category.VIDEO_CARDS)
                self.assertEqual(
                    list(response.context["page_obj"]), [self.other_gpu, self.gpu]
                )
                self.assertFalse(response.context["has_active_filters"])
                self.assertContains(response, 'id="catalog-search-video_cards"')

                self.assertContains(response, f'hx-get="{url}"')
                self.assertNotContains(response, 'id="catalog-search-processors"')

    def test_preserved_input_has_distinct_ids_for_each_category(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, 'id="catalog-search-processors"')
        self.assertNotContains(response, 'id="catalog-search-video_cards"')


class PerformanceBalanceTests(SimpleTestCase):
    def test_balance_is_relative_and_unknown_data_is_not_perfect(self):
        self.assertEqual(balance_percent(70, 100), 70)
        self.assertEqual(balance_percent(100, 70), 70)
        self.assertEqual(balance_percent(0, 0), 0)

    def test_weakest_cpu_keeps_a_positive_score_and_duplicates_do_not_set_scale(self):
        weak = Component(
            category=Category.PROCESSORS, cpu_cores=2, cpu_boost_clock_mhz=3000
        )
        strong = Component(
            category=Category.PROCESSORS, cpu_cores=8, cpu_boost_clock_mhz=4000
        )
        references = performance_references([weak] * 20 + [strong])
        self.assertEqual(normalized_perf_score(strong, references), 100)
        self.assertGreater(normalized_perf_score(weak, references), 0)
        self.assertLess(normalized_perf_score(weak, references), 70)
