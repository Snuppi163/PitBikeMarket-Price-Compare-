"""Сравнение каталога с прайсом поставщика."""
import argparse
import csv
import re
import sys
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path


NEW = "Новые товары"
CHANGED = "Товары с изменениями"
UNCHANGED = "Товары без изменений"
REVIEW = "Товары на ручную проверку"
MISSING = "Товары каталога, отсутствующие в прайсе"
CATEGORIES = (NEW, CHANGED, UNCHANGED, REVIEW, MISSING)


@dataclass(frozen=True)
class Values:
    price: Fraction
    stock: int
    pack_size: int | None = None

    @property
    def unit_price(self):
        return self.price / self.pack_size if self.pack_size is not None else self.price

    @property
    def units(self):
        return self.stock * self.pack_size if self.pack_size is not None else self.stock


@dataclass(frozen=True)
class Row:
    line: int
    article: str
    name: str = ""
    values: Values | None = None
    errors: tuple[str, ...] = ()
    zero_price: bool = False


@dataclass
class Group:
    rows: list[Row]
    records: dict[tuple[str, Values], list[Row]]

    @property
    def values(self):
        if len(self.records) == 1 and all(not row.errors for row in self.rows):
            (_, values), = self.records
            return values
        return None

    @property
    def needs_review(self):
        return self.values is None or any(row.zero_price for row in self.rows)


@dataclass(frozen=True)
class Comparison:
    article: str
    catalog: Group | None
    supplier: Group | None
    category: str


def parse_number(raw, label, errors, *, integer=False, positive=False):
    raw = raw.strip()
    if not raw:
        errors.append(f"{label}: пустое значение")
        return None

    try:
        if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", raw):
            raise ValueError
        number = Fraction(raw)
    except ValueError:
        errors.append(f"{label}: некорректное число {raw!r}")
        return None

    if integer and number.denominator != 1:
        errors.append(f"{label}: требуется целое число")
    elif positive and number <= 0:
        errors.append(f"{label}: требуется число больше нуля")
    elif number < 0:
        errors.append(f"{label}: отрицательное значение")
    else:
        return int(number) if integer else number
    return None


def parse_row(fields, line, *, supplier):
    article = fields[0].strip().upper() if fields else ""
    errors = []
    if not article:
        errors.append("пустой артикул")

    expected = 5 if supplier else 3
    if len(fields) != expected:
        errors.append(f"ожидалось {expected} столбцов, получено {len(fields)}")
        return Row(line, article, errors=tuple(errors))

    if supplier:
        _, name, price_text, pack_text, stock_text = fields
        price = parse_number(price_text, "цена упаковки", errors)
        pack_size = parse_number(pack_text, "штук в упаковке", errors, integer=True, positive=True)
        stock = parse_number(stock_text, "остаток упаковок", errors, integer=True)
    else:
        _, price_text, stock_text = fields
        name, pack_size = "", None
        price = parse_number(price_text, "цена за штуку", errors)
        stock = parse_number(stock_text, "остаток в штуках", errors, integer=True)

    values = None if errors else Values(price, stock, pack_size)
    return Row(line, article, name.strip(), values, tuple(errors), zero_price=price == 0)


def read_rows(path, *, supplier):
    rows = []
    try:
        with path.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.reader(source, delimiter=";", strict=True)
            while True:
                line = reader.line_num + 1
                try:
                    fields = next(reader)
                except StopIteration:
                    break
                except csv.Error as error:
                    raise ValueError(
                        f"{path}, строка {line}, артикул не определён. "
                        f"Невозможно безопасно разобрать CSV ({error})."
                    ) from error
                rows.append(parse_row(fields, line, supplier=supplier))
    except UnicodeError as error:
        raise ValueError(f"{path}: не удалось прочитать файл в кодировке UTF-8.") from error
    except OSError as error:
        raise ValueError(f"{path}: не удалось открыть или прочитать файл ({error.strerror}).") from error
    return rows


def group_rows(rows):
    groups = {}
    for row in rows:
        if not row.article:
            continue
        group = groups.setdefault(row.article, Group([], {}))
        group.rows.append(row)
        if row.values is not None:
            group.records.setdefault((row.name, row.values), []).append(row)
    return groups


def compare(catalog, supplier):
    comparisons = []
    for article in sorted(catalog.keys() | supplier.keys()):
        old, new = catalog.get(article), supplier.get(article)
        if any(group.needs_review for group in (old, new) if group is not None):
            category = REVIEW
        elif old is None:
            category = NEW
        elif new is None:
            category = MISSING
        elif (old.values.unit_price, old.values.units) == (new.values.unit_price, new.values.units):
            category = UNCHANGED
        else:
            category = CHANGED
        comparisons.append(Comparison(article, old, new, category))
    return comparisons


def format_price(price):
    if price.denominator == 1:
        return str(price.numerator)

    denominator = price.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        twos += 1
        denominator //= 2
    while denominator % 5 == 0:
        fives += 1
        denominator //= 5
    if denominator != 1:
        return str(price)

    places = max(twos, fives)
    scaled = abs(price.numerator) * 10 ** places // price.denominator
    whole, decimal = divmod(scaled, 10 ** places)
    sign = "-" if price < 0 else ""
    return f"{sign}{whole}.{decimal:0{places}d}"


def display_text(value):
    return value.replace("\r", r"\r").replace("\n", r"\n")


def source_label(path, rows, article):
    lines = ", ".join(str(row.line) for row in rows)
    label = "строка" if len(rows) == 1 else "строки"
    return f"{path}, {label} {lines}, {display_text(article) or 'артикул не указан'}"


def row_diagnostics(path, row):
    label = source_label(path, [row], row.article)
    messages = [f"{label} — {reason}." for reason in row.errors]
    if row.zero_price:
        messages.append(f"{label} — явно указана нулевая цена.")
    return messages


def review_reasons(path, group, article):
    reasons = [message for row in group.rows for message in row_diagnostics(path, row)]
    if len(group.records) > 1:
        label = source_label(path, group.rows, article)
        reasons.append(f"{label} — конфликт исходных записей.")
    for (name, values), rows in group.records.items():
        label = source_label(path, rows, article)
        if group.values is None:
            description = f"{format_price(values.unit_price)} руб./шт., {values.units} шт."
            if values.pack_size is not None:
                description += (
                    f" (упаковка {values.pack_size} шт., {format_price(values.price)} руб., "
                    f"остаток {values.stock} уп.)"
                )
            name_info = f"{display_text(name)}, " if name else ""
            reasons.append(f"{label} — данные корректной строки: {name_info}{description}")
    return reasons


def show_transition(label, old, new, formatter, show_delta):
    old_text = "—" if old is None else formatter(old)
    new_text = "—" if new is None else formatter(new)
    delta = ""
    if show_delta:
        difference = new - old
        sign = "+" if difference > 0 else ""
        delta = f" (разница {sign}{formatter(difference)})"
    return f"{label}: {old_text} → {new_text}{delta}"


def product_lines(item, catalog_path, supplier_path):
    old = item.catalog.values if item.catalog is not None else None
    new = item.supplier.values if item.supplier is not None else None
    names = dict.fromkeys(row.name for row in item.supplier.rows if row.name) if item.supplier else {}
    title = display_text(item.article)
    if names:
        title += " — " + " / ".join(display_text(name) for name in names)
    lines = [f"  {title}"]

    old_price, new_price = (value.unit_price if value is not None else None for value in (old, new))
    old_stock, new_stock = (value.units if value is not None else None for value in (old, new))
    changed = item.category == CHANGED
    lines.append("    " + show_transition("Цена, руб./шт.", old_price, new_price, format_price, changed))
    lines.append("    " + show_transition("Остаток, шт.", old_stock, new_stock, str, changed))
    if changed:
        fields = [name for name, before, after in (
            ("цена", old_price, new_price), ("остаток", old_stock, new_stock)
        ) if before != after]
        lines.append(f"    Изменившиеся поля: {', '.join(fields)}.")

    remaining = old_stock if item.supplier is None else new_stock
    if remaining == 0:
        publication = "недоступна (нулевой остаток)"
    elif item.category == REVIEW:
        publication = "не определена (ручная проверка)"
    elif item.category == MISSING:
        publication = "не определена (товара нет в прайсе)"
    else:
        publication = "доступна"
    lines.append(f"    Публикация: {publication}.")

    for path, group in ((catalog_path, item.catalog), (supplier_path, item.supplier)):
        if group is None:
            continue
        lines.append(f"    Источник: {source_label(path, group.rows, item.article)}.")
        if item.category == REVIEW and group.needs_review:
            lines.extend(f"    {reason}" for reason in review_reasons(path, group, item.article))
    return lines


def render_report(catalog_path, catalog_rows, supplier_path, supplier_rows):
    catalog, supplier = group_rows(catalog_rows), group_rows(supplier_rows)
    by_category = {category: [] for category in CATEGORIES}
    for item in compare(catalog, supplier):
        by_category[item.category].append(item)

    lines = ["Сравнение каталога и прайса", ""]
    sources = ((catalog_path, catalog_rows, catalog), (supplier_path, supplier_rows, supplier))
    for label, (path, rows, groups) in zip(("Каталог", "Прайс"), sources):
        lines.append(f"{label} ({path}): записей CSV — {len(rows)}, уникальных артикулов — {len(groups)}.")
    lines.append(f"Уникальных артикулов в двух файлах: {len(catalog.keys() | supplier.keys())}.")

    for category, items in by_category.items():
        lines.extend(("", f"{category} ({len(items)})"))
        for item in items:
            lines.extend(product_lines(item, catalog_path, supplier_path))

    warnings = []
    unassigned = []
    for path, rows, groups in sources:
        for article, group in groups.items():
            for matches in group.records.values():
                if len(matches) > 1:
                    label = source_label(path, matches, article)
                    warnings.append(f"  {label} — одинаковые записи учтены один раз.")
        unassigned.extend((path, row) for row in rows if not row.article)

    lines.extend(("", f"Предупреждения об одинаковых дублях ({len(warnings)})", *warnings))
    lines.extend(("", f"Ошибочные записи без артикула ({len(unassigned)})"))
    for path, row in unassigned:
        lines.extend(f"  {message}" for message in row_diagnostics(path, row))
    return "\n".join(lines) + "\n"


def save_report(output, report, inputs):
    for source in inputs:
        if output.resolve() == source.resolve() or (output.exists() and output.samefile(source)):
            raise ValueError(f"{output}: файл отчёта совпадает с входным файлом {source}.")
    output.write_text(report, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Сравнить каталог товаров и прайс поставщика.")
    parser.add_argument("catalog", type=Path, help="текущий каталог CSV")
    parser.add_argument("supplier", type=Path, help="новый прайс CSV")
    parser.add_argument("-o", "--output", type=Path, help="дополнительно сохранить отчёт в файл")
    args = parser.parse_args()
    try:
        catalog = read_rows(args.catalog, supplier=False)
        supplier = read_rows(args.supplier, supplier=True)
        report = render_report(args.catalog, catalog, args.supplier, supplier)
        if args.output is not None:
            save_report(args.output, report, (args.catalog, args.supplier))
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    print(report, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
