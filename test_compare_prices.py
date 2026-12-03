import os
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import compare_prices as prices


PROJECT = Path(__file__).resolve().parent


class TemporaryFiles(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def write(self, filename, content, *, encoding="utf-8"):
        path = self.directory / filename
        with path.open("w", encoding=encoding, newline="") as file:
            file.write(content)
        return path


class TestInput(TemporaryFiles):
    def test_bom_quotes_and_physical_line_numbers(self):
        path = self.write(
            "новый прайс.csv",
            ' part-A/9 ;"Ключ; ""мини""\r\nс ручкой";1;3;2\r\nPARTA/9;;9;1;0\r\n',
            encoding="utf-8-sig",
        )
        first, second = prices.read_rows(path, supplier=True)
        self.assertEqual((first.line, second.line), (1, 3))
        self.assertEqual((first.article, second.article), ("PART-A/9", "PARTA/9"))
        self.assertEqual(first.name, 'Ключ; "мини"\r\nс ручкой')
        self.assertEqual(second.name, "")
        self.assertEqual(first.values.unit_price, Fraction(1, 3))
        self.assertEqual(first.values.units, 6)
        self.assertEqual(second.values.units, 0)

    def test_exact_money_and_integral_quantities(self):
        catalog = prices.parse_row(["Q", "12.340", "4.00"], 1, supplier=False)
        supplier = prices.parse_row(["Q", "", "37.02", "3.0", "2"], 2, supplier=True)
        self.assertEqual(catalog.values.unit_price, Fraction(617, 50))
        self.assertEqual(catalog.values.units, 4)
        self.assertEqual(supplier.values.unit_price, Fraction(617, 50))
        self.assertEqual(supplier.values.units, 6)
        self.assertEqual(prices.format_price(Fraction(617, 50)), "12.34")
        self.assertEqual(prices.format_price(Fraction(-1, 3)), "-1/3")
        self.assertEqual(prices.format_price(Fraction(-1, 40)), "-0.025")

    def test_invalid_supplier_numbers(self):
        cases = [
            (2, "", "цена упаковки: пустое значение"),
            (2, "-10", "цена упаковки: отрицательное значение"),
            (2, "NaN", "цена упаковки: некорректное число"),
            (2, "-Infinity", "цена упаковки: некорректное число"),
            (2, "1/3", "цена упаковки: некорректное число"),
            (3, "", "штук в упаковке: пустое значение"),
            (3, "0", "штук в упаковке: требуется число больше нуля"),
            (3, "-2", "штук в упаковке: требуется число больше нуля"),
            (3, "2.5", "штук в упаковке: требуется целое число"),
            (4, "", "остаток упаковок: пустое значение"),
            (4, "-1", "остаток упаковок: отрицательное значение"),
            (4, "1.5", "остаток упаковок: требуется целое число"),
            (4, "Infinity", "остаток упаковок: некорректное число"),
        ]
        for index, raw, reason in cases:
            with self.subTest(index=index, raw=raw):
                fields = ["Q", "Деталь", "10", "2", "1"]
                fields[index] = raw
                row = prices.parse_row(fields, 8, supplier=True)
                self.assertIsNone(row.values)
                self.assertTrue(row.errors[0].startswith(reason), row.errors)
                self.assertFalse(row.zero_price)

    def test_bad_rows_do_not_hide_later_rows(self):
        path = self.write("catalog.csv", " ;5;1\nQ;5\nR;-5;-1\n\nS;0;1\nT;1;2\n")
        rows = prices.read_rows(path, supplier=False)
        self.assertEqual([row.line for row in rows], [1, 2, 3, 4, 5, 6])
        self.assertEqual(rows[0].errors, ("пустой артикул",))
        self.assertEqual((rows[1].article, rows[1].errors), ("Q", (
            "ожидалось 3 столбцов, получено 2",
        )))
        self.assertEqual(rows[2].errors, (
            "цена за штуку: отрицательное значение",
            "остаток в штуках: отрицательное значение",
        ))
        self.assertIn("пустой артикул", rows[3].errors)
        self.assertTrue(rows[4].zero_price)
        self.assertEqual(rows[4].values.unit_price, 0)
        self.assertEqual(rows[4].errors, ())
        self.assertEqual(rows[5].values.units, 2)

    def test_empty_and_bom_only_files(self):
        for encoding in ("utf-8", "utf-8-sig"):
            with self.subTest(encoding=encoding):
                path = self.write("empty.csv", "", encoding=encoding)
                self.assertEqual(prices.read_rows(path, supplier=True), [])


class TestComparison(unittest.TestCase):
    def rows(self, records, *, supplier):
        return [
            prices.parse_row(fields, line, supplier=supplier)
            for line, fields in enumerate(records, 1)
        ]

    def test_identical_duplicates_in_both_files(self):
        old = self.rows([[" custom-A ", "4.5", "6"], ["CUSTOM-A", "4.50", "6.0"]], supplier=False)
        new = self.rows([[" custom-a", " Гайка ", "9", "2", "3"], ["CUSTOM-A ", "Гайка", "9.0", "2.0", "3"]], supplier=True)
        catalog = prices.group_rows(old)
        supplier = prices.group_rows(new)
        item, = prices.compare(catalog, supplier)
        self.assertEqual((item.article, item.category), ("CUSTOM-A", prices.UNCHANGED))
        self.assertEqual((item.catalog.values.units, item.supplier.values.units), (6, 6))
        report = prices.render_report(Path("catalog.csv"), old, Path("supplier.csv"), new)
        self.assertIn("Предупреждения об одинаковых дублях (2)", report)
        self.assertIn("catalog.csv, строки 1, 2, CUSTOM-A — одинаковые", report)
        self.assertIn("supplier.csv, строки 1, 2, CUSTOM-A — одинаковые", report)

    def test_conflicting_origin_values_even_when_unit_values_match(self):
        first = ["X", "Гайка", "10", "1", "6"]
        alternatives = [
            ["X", "Гайка", "11", "1", "6"], ["X", "Гайка", "10", "1", "5"],
            ["X", "Винт", "10", "1", "6"], ["X", "Гайка", "20", "2", "3"],
        ]
        for other in alternatives:
            with self.subTest(other=other):
                new = prices.group_rows(self.rows([first, first, other], supplier=True))
                item, = prices.compare({}, new)
                self.assertEqual(item.category, prices.REVIEW)
                self.assertIsNone(item.supplier.values)
                self.assertEqual([row.line for row in item.supplier.rows], [1, 2, 3])

    def test_valid_and_bad_duplicates_are_quarantined(self):
        old = self.rows([["X", "9", "3"], ["Y", "10", "2"], ["Y", "11", "2"]], supplier=False)
        new = self.rows([["X", "Деталь", "10", "1", "3"], [" x ", "Деталь", "", "1", "3"],
                         ["Y", "Деталь", "12", "1", "2"], ["Z", "1"]], supplier=True)
        results = prices.compare(prices.group_rows(old), prices.group_rows(new))
        self.assertEqual([(item.article, item.category) for item in results], [
            ("X", prices.REVIEW), ("Y", prices.REVIEW), ("Z", prices.REVIEW),
        ])
        report = prices.render_report(Path("catalog.csv"), old, Path("supplier.csv"), new)
        self.assertIn("supplier.csv, строки 1, 2, X", report)
        self.assertIn("supplier.csv, строка 2, X — цена упаковки: пустое значение.", report)
        self.assertIn("catalog.csv, строки 2, 3, Y — конфликт исходных записей.", report)
        self.assertIn("supplier.csv, строка 4, Z — ожидалось 5 столбцов, получено 2.", report)

    def test_each_category_and_change_fields_with_new_input(self):
        old = self.rows([
            ["A-1", "6", "3"], ["A2", "12", "5"], ["A3", "10", "2"],
            ["A4", "0.1", "3"], ["A6", "5", "9"], ["A7", "0.333333333333333333333333333333", "3"],
        ], supplier=False)
        new = self.rows([
            ["a-1", "Цена", "19", "3", "1"], ["A2", "Остаток", "24", "2", "0"],
            ["A3", "Оба поля", "20", "4", "3"], ["A4", "Без изменений", "0.3", "3", "1"],
            ["A5", "Новый", "2", "3", "1"], ["A7", "Точная цена", "1", "3", "1"],
        ], supplier=True)
        results = prices.compare(prices.group_rows(old), prices.group_rows(new))
        self.assertEqual([(item.article, item.category) for item in results], [
            ("A-1", prices.CHANGED), ("A2", prices.CHANGED), ("A3", prices.CHANGED),
            ("A4", prices.UNCHANGED), ("A5", prices.NEW), ("A6", prices.MISSING), ("A7", prices.CHANGED),
        ])
        report = prices.render_report(Path("catalog.csv"), old, Path("supplier.csv"), new)
        self.assertIn("Цена, руб./шт.: 6 → 19/3 (разница +1/3)\n"
                      "    Остаток, шт.: 3 → 3 (разница 0)\n"
                      "    Изменившиеся поля: цена.", report)
        self.assertIn("Остаток, шт.: 5 → 0 (разница -5)\n"
                      "    Изменившиеся поля: остаток.\n"
                      "    Публикация: недоступна (нулевой остаток).", report)
        self.assertIn("Цена, руб./шт.: 10 → 5 (разница -5)\n"
                      "    Остаток, шт.: 2 → 12 (разница +10)\n"
                      "    Изменившиеся поля: цена, остаток.", report)
        self.assertIn("разница +1/3000000000000000000000000000000", report)
        self.assertIn("A6\n    Цена, руб./шт.: 5 → —\n    Остаток, шт.: 9 → —", report)

    def test_zero_price_and_rows_without_an_article(self):
        old = self.rows([["A", "0", "4"]], supplier=False)
        new = self.rows([["B", "Деталь", "0", "1", "-1"], [" ", "", "12", "1", "4"]], supplier=True)
        report = prices.render_report(Path("catalog.csv"), old, Path("supplier.csv"), new)
        self.assertIn("Товары на ручную проверку (2)", report)
        self.assertIn("Цена, руб./шт.: 0 → —", report)
        self.assertIn("catalog.csv, строка 1, A — явно указана нулевая цена.", report)
        self.assertIn("supplier.csv, строка 1, B — явно указана нулевая цена.", report)
        self.assertIn("Ошибочные записи без артикула (1)", report)
        self.assertIn("supplier.csv, строка 2, артикул не указан — пустой артикул.", report)


class TestCLI(TemporaryFiles):
    def run_cli(self, catalog, supplier, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(PROJECT / "compare_prices.py"), str(catalog), str(supplier), *args],
            cwd=cwd or self.directory, capture_output=True, encoding="utf-8", check=False,
        )

    def test_given_files_and_saved_report(self):
        output = self.directory / "отчёт.txt"
        result = self.run_cli("catalog.csv", "supplier.csv", "-o", str(output), cwd=PROJECT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(output.read_text(encoding="utf-8"), result.stdout)
        expected_headings = [
            "Каталог (catalog.csv): записей CSV — 6, уникальных артикулов — 6.",
            "Прайс (supplier.csv): записей CSV — 10, уникальных артикулов — 8.",
            "Новые товары (1)", "Товары с изменениями (3)", "Товары без изменений (1)",
            "Товары на ручную проверку (3)", "Товары каталога, отсутствующие в прайсе (0)",
            "Предупреждения об одинаковых дублях (1)",
        ]
        for expected in expected_headings:
            self.assertIn(expected, result.stdout.splitlines())
        self.assertIn("Цена, руб./шт.: 220 → 240 (разница +20)", result.stdout)
        self.assertIn("Остаток, шт.: 2 → 20 (разница +18)", result.stdout)

    def test_missing_input_and_bad_csv_are_fatal(self):
        catalog = self.write("any.csv", "X;5;6\n")
        output = self.write("existing.txt", "старый отчёт")
        damaged = self.write("broken.csv", 'X;Деталь;12;1;7\nY;"незакрыто\n')
        missing = self.directory / "missing.csv"
        bad_encoding = self.directory / "bad-utf8.csv"
        bad_encoding.write_bytes(b"X;\xff;5;1;3\n")
        for path, message in (
            (missing, "не удалось открыть"), (damaged, "строка 2"),
            (bad_encoding, "UTF-8"),
        ):
            with self.subTest(path=path):
                result = self.run_cli(catalog, path, "--output", str(output))
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn(path.name, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(output.read_text(encoding="utf-8"), "старый отчёт")

    def test_empty_cli_and_missing_product(self):
        catalog = self.write("stock.csv", "X;120;0\n")
        blank = self.write("blank.csv", "")
        result = self.run_cli(catalog, blank)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Товары каталога, отсутствующие в прайсе (1)", result.stdout)
        self.assertIn("Остаток, шт.: 0 → —", result.stdout)
        self.assertIn("Публикация: недоступна (нулевой остаток).", result.stdout)
        both_empty = self.run_cli(blank, blank)
        self.assertEqual(both_empty.returncode, 0, both_empty.stderr)
        self.assertIn("Уникальных артикулов в двух файлах: 0.", both_empty.stdout)

    def test_input_cannot_be_overwritten(self):
        catalog = self.write("stock.csv", "X;5;6\n")
        supplier = self.write("feed.csv", "X;Деталь;12;1;7\n")
        original_catalog, original_supplier = catalog.read_bytes(), supplier.read_bytes()
        for output in (catalog, supplier, Path(".") / catalog.name):
            with self.subTest(output=output):
                result = self.run_cli(catalog, supplier, "-o", str(output))
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("файл отчёта совпадает с входным файлом", result.stderr)
                self.assertEqual(catalog.read_bytes(), original_catalog)
                self.assertEqual(supplier.read_bytes(), original_supplier)

    def test_input_cannot_be_overwritten_through_link(self):
        catalog = self.write("stock.csv", "X;5;6\n")
        supplier = self.write("feed.csv", "X;Деталь;12;1;7\n")
        link = self.directory / "report.txt"
        try:
            os.link(supplier, link)
        except (NotImplementedError, OSError):
            self.skipTest("Файловая система не поддерживает создание жёсткой ссылки.")
        original = supplier.read_bytes()
        result = self.run_cli(catalog, supplier, "-o", str(link))
        self.assertEqual(result.returncode, 1)
        self.assertIn("файл отчёта совпадает с входным файлом", result.stderr)
        self.assertEqual(supplier.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
