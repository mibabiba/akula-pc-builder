import json
import re
from decimal import Decimal, InvalidOperation
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError

from apps.catalog.models import Category, Component


def _leading_int(text) -> int:
    """Первое число в строке, например '16 ГБ GDDR7' -> 16."""
    m = re.search(r"\d+", str(text or ""))
    return int(m.group()) if m else 0


def _max_value(text, unit: str) -> float:
    """Наибольшее число перед указанной единицей, например
    '6 x 3.3 ГГц - 4.9 ГГц' c unit='ГГц' -> 4.9."""
    matches = re.findall(rf"(\d+(?:[.,]\d+)?)\s*{unit}", str(text or ""))
    if not matches:
        return 0.0
    return max(float(x.replace(",", ".")) for x in matches)


class Command(BaseCommand):
    help = "Импорт каталога DNS (catalog_detailed.json) с нормализацией полей и скачиванием картинок"

    def add_arguments(self, parser):
        parser.add_argument(
            "json_path",
            nargs="?",
            default=str(settings.BASE_DIR / "catalog_detailed.json"),
            help="Путь к json-файлу (по умолчанию catalog_detailed.json в корне проекта).",
        )
        parser.add_argument(
            "--no-images",
            action="store_true",
            help="Не скачивать картинки (быстрее, удобно для первого прогона / отладки).",
        )
        parser.add_argument(
            "--force-images",
            action="store_true",
            help="Перекачать картинку, даже если она уже сохранена для этого товара.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Импортировать только первые N записей (для теста).",
        )

    def handle(self, *args, **options):
        json_path = options["json_path"]
        download_images = not options["no_images"]
        force_images = options["force_images"]

        try:
            with open(json_path, "r", encoding="utf-8") as f:
                products = json.load(f)
        except FileNotFoundError:
            raise CommandError(
                f"Файл не найден: {json_path}. Укажи путь первым аргументом команды."
            )
        except json.JSONDecodeError as e:
            raise CommandError(f"Битый JSON в {json_path}: {e}")

        if options["limit"]:
            products = products[: options["limit"]]

        if download_images:
            try:
                import requests  # noqa: F401
                from PIL import Image  # noqa: F401
            except ImportError:
                raise CommandError(
                    "Для скачивания картинок нужны пакеты 'requests' и 'Pillow': "
                    "pip install requests pillow. "
                    "Либо запусти команду с флагом --no-images."
                )

        self.stdout.write(f"Найдено {len(products)} записей в {json_path}. Начинаем импорт...")

        created_count = 0
        updated_count = 0
        skipped_count = 0
        image_errors = 0

        for index, item in enumerate(products, start=1):
            # Битые записи, где парсер вместо товара записал ошибку (WAF/403 и т.п.)
            code = item.get("Код товара")
            if "Ошибка" in item or not code or code == "Не найден":
                skipped_count += 1
                continue

            specs = item.get("Характеристики", {}) or {}
            category_slug = item.get("category", "")

            # ── цена: строки вроде "Не найдена" превращаем в 0, чистим пробелы-разделители ──
            raw_price = str(item.get("Цена", "0")).replace(" ", "").replace("\xa0", "")
            try:
                price = Decimal(raw_price)
            except (InvalidOperation, ValueError, TypeError):
                price = Decimal("0")

            in_stock = price > 0

            # ── бренд: первое слово характеристики "Модель" (там она без
            # категорийного префикса из "Название", вроде "Кулер"/"Процессор") ──
            raw_model = (specs.get("Модель") or "").strip()
            brand = raw_model.split()[0] if raw_model else ""

            # ── сокет (CPU, материнки, кулеры) ──
            socket = (specs.get("Сокет") or "").strip()

            # ── тип памяти: у материнок это часть значения "Слотов памяти": "2, DDR4" ──
            ram_text = (
                specs.get("Тип памяти")
                or specs.get("Тип поддерживаемой памяти")
                or specs.get("Слотов памяти")
                or ""
            ).upper()
            if "DDR5" in ram_text:
                ram_type = "DDR5"
            elif "DDR4" in ram_text:
                ram_type = "DDR4"
            elif "DDR3" in ram_text:
                ram_type = "DDR3"
            else:
                ram_type = ""

            # ── TDP (CPU, иногда видеокарты) ──
            raw_tdp = specs.get("Тепловыделение") or specs.get("Максимальное энергопотребление") or ""
            tdp_digits = "".join(ch for ch in str(raw_tdp) if ch.isdigit())
            tdp_watts = int(tdp_digits) if tdp_digits else 0

            # ── поля, специфичные для БП и видеокарт ──
            psu_wattage = 0
            recommended_psu_watts = 0
            if category_slug == Category.PSU:
                raw_psu = specs.get("Мощность (номинал)") or specs.get("Выходная мощность") or ""
                digits = "".join(ch for ch in str(raw_psu) if ch.isdigit())
                psu_wattage = int(digits) if digits else 0
            elif category_slug == Category.VIDEO_CARDS:
                raw_rec_psu = specs.get("Рекомендуемый блок питания") or ""
                digits = "".join(ch for ch in str(raw_rec_psu) if ch.isdigit())
                recommended_psu_watts = int(digits) if digits else 0

            # ── эвристика производительности: CPU (ядра + макс. частота) ──
            cpu_cores = 0
            cpu_boost_clock_mhz = 0
            if category_slug == Category.PROCESSORS:
                cpu_cores = _leading_int(specs.get("Общее количество ядер"))
                clock_text = " ".join(
                    [
                        specs.get("Производительные ядра", "") or "",
                        specs.get("Энергоэффективные ядра", "") or "",
                    ]
                )
                cpu_boost_clock_mhz = int(round(_max_value(clock_text, "ГГц") * 1000))

            # ── эвристика производительности: GPU (память + шина + частота чипа) ──
            gpu_vram_gb = 0
            gpu_bus_width_bit = 0
            gpu_core_clock_mhz = 0
            if category_slug == Category.VIDEO_CARDS:
                gpu_vram_gb = _leading_int(specs.get("Видеопамять"))
                gpu_bus_width_bit = _leading_int(specs.get("Шина памяти"))
                gpu_core_clock_mhz = int(round(_max_value(specs.get("Частота видеочипа"), "МГц")))

            component, created = Component.objects.update_or_create(
                product_code=code,
                defaults={
                    "category": category_slug,
                    "category_name": item.get("category_name", ""),
                    "name": item.get("Название", ""),
                    "price": price,
                    "specs": specs,
                    "brand": brand,
                    "socket": socket,
                    "ram_type": ram_type,
                    "tdp_watts": tdp_watts,
                    "psu_wattage": psu_wattage,
                    "recommended_psu_watts": recommended_psu_watts,
                    "cpu_cores": cpu_cores,
                    "cpu_boost_clock_mhz": cpu_boost_clock_mhz,
                    "gpu_vram_gb": gpu_vram_gb,
                    "gpu_bus_width_bit": gpu_bus_width_bit,
                    "gpu_core_clock_mhz": gpu_core_clock_mhz,
                    "in_stock": in_stock,
                },
            )
            created_count += 1 if created else 0
            updated_count += 0 if created else 1

            # ── скачивание картинки в static/<category>/<код>.webp ──
            raw_img_url = item.get("Главное изображение")
            need_image = force_images or not component.image
            if download_images and raw_img_url and need_image and raw_img_url.startswith("http"):
                import requests
                from PIL import Image

                try:
                    response = requests.get(raw_img_url, timeout=5)
                    response.raise_for_status()
                    img = Image.open(BytesIO(response.content)).convert("RGB")

                    webp_io = BytesIO()
                    img.save(webp_io, format="WEBP", quality=80)

                    component.image.save(
                        f"{component.product_code}.webp", ContentFile(webp_io.getvalue()), save=True
                    )
                except Exception as e:
                    image_errors += 1
                    self.stdout.write(f"  картинка не скачалась для {component.product_code}: {e}")

            if index % 100 == 0:
                self.stdout.write(f"Обработано: {index}/{len(products)}")

        self.stdout.write(
            self.style.SUCCESS(
                f"Готово. Создано: {created_count}, обновлено: {updated_count}, "
                f"пропущено (битые записи): {skipped_count}, ошибок картинок: {image_errors}."
            )
        )
