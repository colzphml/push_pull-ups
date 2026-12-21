"""Проверка и выпуск недели make-week."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from html import unescape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from urllib.parse import urljoin


ROOT = Path(__file__).resolve().parents[1]
VOID_TAGS = set("area base br col embed hr img input link meta param source track wbr".split())
# Правила разбора соответствуют assets/tracker-parse.js.
TRACKABLE = {"push", "pull", "mob", "kb", "cold", "steps"}
WINDOW_ALIASES = {"душ дня": "душ", "душ вечера": "душ", "за день": "день"}
PRIVATE = re.compile(
    r"укол|доз[аыуео]|препарат|тирзепатид|привив|вакцин|грипп|столбняк|дифтер",
    re.IGNORECASE,
)
FACT_FIELDS = ("done", "actual", "felt", "note")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


class Element:
    def __init__(self, tag, attrs=()):
        self.tag = tag
        self.attrs = dict(attrs)
        self.classes = set(self.attrs.get("class", "").split())
        self.children = []

    def elements(self, css_class=None, tag=None):
        for child in self.children:
            if isinstance(child, Element):
                if (css_class is None or css_class in child.classes) and (tag is None or tag == child.tag):
                    yield child
                yield from child.elements(css_class, tag)

    def text(self):
        return "".join(child.text() if isinstance(child, Element) else child for child in self.children)


class Document(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.root = Element("")
        self.stack = [self.root]
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        element = Element(tag, ((key, value or "") for key, value in attrs))
        self.stack[-1].children.append(element)
        if tag not in VOID_TAGS:
            self.stack.append(element)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.stack.pop()

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def check_privacy(values, scope):
    if any(isinstance(value, str) and PRIVATE.search(value) for value in values):
        raise RuntimeError(f"В {scope} обнаружен признак приватных данных.")


def week_cards(root, week_file, days):
    source = (root / week_file).read_text(encoding="utf-8")
    page = Document(source).root
    check_privacy((unescape(source), page.text()), "HTML недели")
    links = list(page.elements("back-link", "a"))
    require(len(links) == 1 and links[0].attrs.get("href") == "../../index.html",
            "В неделе нужна одна ссылка back-link на ../../index.html.")
    scripts = [script for script in page.elements(tag="script")
               if script.attrs.get("src") == "../../assets/tracker.js"]
    require(len(scripts) == 1 and scripts[0].attrs.get("type") == "module",
            "В неделе нужен один модуль ../../assets/tracker.js.")

    columns = list(page.elements("day-col"))
    require([column.attrs.get("data-date") for column in columns] == days,
            "В HTML нужны семь колонок с датами недели по порядку.")
    cards = []
    for day, column in zip(days, columns):
        wraps = list(column.elements("flip-wrap"))
        require(wraps, f"В колонке {day} нет карточек.")
        for position, wrap in enumerate(wraps, 1):
            fields = {}
            for css_class in ("meal-type-dot", "meal-type", "meal-title", "meal-kcal"):
                matches = list(wrap.elements(css_class))
                require(len(matches) == 1, f"В карточке {day} №{position} нужен один элемент {css_class}.")
                fields[css_class] = matches[0]
            dot = re.search(r"\bdot-([a-z]+)\b", fields["meal-type-dot"].attrs.get("class", ""), re.ASCII)
            require(dot and dot[1] in TRACKABLE, f"В карточке {day} №{position} неизвестный блок.")
            window = fields["meal-type"].text().split("·", 1)[0].strip().lower()
            window = WINDOW_ALIASES.get(window, window)
            title = fields["meal-title"].text().strip()
            planned = fields["meal-kcal"].text().strip()
            require(window and title and planned, f"В карточке {day} №{position} пустое поле плана.")
            cards.append((day, dot[1], window, title, planned))
    require(len(cards) == sum(1 for _ in page.elements("flip-wrap")),
            "Карточки должны принадлежать колонкам дней.")
    return cards


def check_index(root, week_file):
    index = Document((root / "index.html").read_text(encoding="utf-8")).root
    menus = list(index.elements("menu-list"))
    require(len(menus) == 1, "В index.html нужен один список недель.")
    cards = list(menus[0].elements("menu-card", "a"))
    require(cards and cards[0].attrs.get("href") == week_file,
            "Первой в index.html должна стоять карточка новой недели.")
    base = "https://colzphml.github.io/push_pull-ups/"
    target = urljoin(base, week_file)
    links = [link for link in index.elements(tag="a")
             if urljoin(base, link.attrs.get("href", "")).split("#", 1)[0].split("?", 1)[0] == target]
    require(len(links) == 1, "В index.html нужна одна ссылка на новую неделю.")
    card = cards[0]
    attrs = (value for node in (card, *card.elements()) for value in node.attrs.values())
    check_privacy((card.text(), *attrs), "карточке index.html")


def import_key(day, block, title):
    return day, block, title.casefold()


def check_card_keys(cards):
    tracker_keys = set()
    import_keys = set()
    for day, block, window, title, _ in cards:
        # entryKey в assets/tracker-core.js сворачивает пробелы в окне и названии.
        tracker_key = (day, block, " ".join(window.lower().split()), " ".join(title.lower().split()))
        key = import_key(day, block, title)
        require(tracker_key not in tracker_keys, f"Дубликат ключа трекера за {day}.")
        require(key not in import_keys, f"Дубликат ключа импорта за {day}.")
        tracker_keys.add(tracker_key)
        import_keys.add(key)


def previous_facts(root, db, week_start):
    previous = db.execute(
        "SELECT id, week_start, week_end FROM training_weeks WHERE week_start < ? ORDER BY week_start DESC LIMIT 1",
        (week_start,),
    ).fetchone()
    if previous is None:
        return None, 0
    start, end = previous["week_start"], previous["week_end"]
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", start), "Неверная дата прошлой недели в SQLite.")
    log_file = f"history/log/{start}.json"
    try:
        log_text = (root / log_file).read_text(encoding="utf-8")
    except FileNotFoundError:
        # При rebase файл может появиться. Публикация должна заметить это.
        return log_file, 0
    if not log_text.strip():
        return log_file, 0
    try:
        log = json.loads(log_text)
    except ValueError:
        raise RuntimeError("Некорректный JSON лога прошлой недели.") from None
    require(isinstance(log, dict) and log.get("week_start") == start and isinstance(log.get("entries"), list),
            "Неверный формат лога прошлой недели.")

    rows_by_key = defaultdict(list)
    for row in db.execute("SELECT * FROM exercise_log WHERE week_id = ?", (previous["id"],)):
        if isinstance(row["card_title"], str):
            rows_by_key[import_key(row["date"], row["block"], row["card_title"])].append(row)
    checked = 0
    seen = set()
    for position, entry in enumerate(log["entries"], 1):
        message = f"Запись №{position} лога прошлой недели"
        require(isinstance(entry, dict), f"{message} должна быть объектом.")
        block = entry.get("block")
        tombstone = block == "custom" and entry.get("deleted") == 1
        done = entry.get("done")
        if done is None and not tombstone:
            continue
        day, title = entry.get("date"), entry.get("exercise")
        require(isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)
                and start <= day <= end and isinstance(block, str) and block in TRACKABLE | {"custom"}
                and isinstance(title, str) and title.strip(), f"{message} содержит неверный ключ.")
        key = import_key(day, block, title)
        require(key not in seen, f"{message} повторяет ключ импорта.")
        seen.add(key)
        matches = rows_by_key[key]
        if tombstone:
            require(not matches, f"{message} помечена удалённой, но строка есть в SQLite.")
        else:
            require(type(done) is int and done in (0, 1)
                    and all(isinstance(entry.get(field), str) for field in FACT_FIELDS[1:]),
                    f"{message} содержит неверные поля факта.")
            require(len(matches) == 1, f"{message} должна совпадать с одной строкой SQLite.")
            row = matches[0]
            check_privacy((*entry.values(), *row), f"записи №{position} прошлой недели")
            for field in FACT_FIELDS:
                require(row[field] == entry[field], f"{message} отличается в поле {field}.")
        checked += 1
    return log_file, checked


def check_database(root, week_file, days, cards):
    path = root / "history/training.db"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        require([tuple(row) for row in db.execute("PRAGMA integrity_check")] == [("ok",)],
                "SQLite не прошла integrity_check.")
        require(db.execute("PRAGMA foreign_key_check").fetchone() is None,
                "SQLite не прошла foreign_key_check.")
        weeks = db.execute(
            "SELECT * FROM training_weeks WHERE week_start = ? OR filename = ?", (days[0], week_file)
        ).fetchall()
        require(len(weeks) == 1, "В SQLite нужна одна строка новой недели.")
        week = weeks[0]
        require((week["week_start"], week["week_end"], week["filename"]) == (days[0], days[-1], week_file),
                "В SQLite не совпадают даты или путь новой недели.")
        check_privacy(week, "строке новой недели SQLite")
        rows = db.execute("SELECT * FROM exercise_log WHERE week_id = ?", (week["id"],)).fetchall()
        check_privacy((value for row in rows for value in row), "строках плана SQLite")
        require(all(row[field] is None for row in rows for field in (*FACT_FIELDS, "liked")),
                "Поля факта новой недели должны содержать NULL.")
        columns = ("date", "block", "window", "card_title", "planned")
        db_cards = [tuple(row[column] for column in columns) for row in rows]
        expected = Counter(cards)
        actual = Counter(db_cards)
        require(actual == expected, f"HTML и SQLite различаются. Нет строк плана: {sum((expected - actual).values())}. "
                f"Лишних строк: {sum((actual - expected).values())}.")
        return previous_facts(root, db, days[0])


def check_tests(root, week_file):
    paths = ["index.html", week_file, "history/training.db"]
    for options in ([], ["--cached"]):
        result = subprocess.run(["git", "diff", "--check", *options, "--", *paths],
                                cwd=root, capture_output=True)
        require(result.returncode == 0, "git diff --check завершился с ошибкой.")
    untracked = subprocess.run(["git", "ls-files", "--others", "-z", "--", *paths],
                               cwd=root, capture_output=True)
    require(untracked.returncode == 0, "Не удалось проверить новые файлы в Git.")
    for path in untracked.stdout.decode("utf-8").split("\0"):
        if path:
            result = subprocess.run(["git", "diff", "--no-index", "--check", "--", "/dev/null", path],
                                    cwd=root, capture_output=True)
            require(result.returncode in (0, 1) and not result.stdout and not result.stderr,
                    "git diff --check обнаружил ошибку в новом файле.")
    tests = sorted(path.relative_to(root).as_posix() for path in (root / "tests").glob("*.test.js"))
    require(tests, "В tests/ нет файлов *.test.js.")
    result = subprocess.run(["node", "--test", "--test-reporter=tap", *tests],
                            cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
    totals = dict(re.findall(r"^# (tests|pass|fail) (\d+)$", result.stdout, re.MULTILINE))
    require(result.returncode == 0 and totals.get("fail") == "0" and int(totals.get("pass", "0")) > 0,
            f"Тесты Node завершились с ошибкой. Пройдено {totals.get('pass', '0')} из {totals.get('tests', '0')}.")
    return f"{totals['pass']}/{totals.get('tests', totals['pass'])}"


def check_week(root, week_start, week_file):
    days = [(week_start + timedelta(days=offset)).isoformat() for offset in range(7)]
    cards = week_cards(root, week_file, days)
    check_card_keys(cards)
    check_index(root, week_file)
    previous_log, facts = check_database(root, week_file, days, cards)
    tests = check_tests(root, week_file)
    fact_summary = f"отметок сверено {facts}" if facts else "нет данных по отметкам"
    print(f"{days[0]} · карточек сверено {len(cards)} · {fact_summary} · Node {tests} · git diff --check OK")
    return previous_log


def week_date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value and parsed.weekday() == 0:
            return parsed
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Укажи понедельник в формате YYYY-MM-DD.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("check", "publish", "pages"):
        subparser = commands.add_parser(command)
        subparser.add_argument("week_start", type=week_date, metavar="YYYY-MM-DD")
        if command == "pages":
            subparser.add_argument("--commit", default="HEAD", metavar="SHA")
    args = parser.parse_args()
    week_file = f"weeks/{args.week_start.year:04d}/week_{args.week_start.isoformat()}.html"
    try:
        if args.command == "pages":
            from week_release import verify_publication
            print(verify_publication(ROOT, week_file, args.commit))
        else:
            previous_log = check_week(ROOT, args.week_start, week_file)
            if args.command == "publish":
                from week_release import publish_week
                print(publish_week(ROOT, week_file, previous_log))
    except RuntimeError as error:
        print(f"Ошибка. {error}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, UnicodeError, ValueError, OverflowError):
        print("Ошибка чтения файлов недели, SQLite или запуска команды.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
