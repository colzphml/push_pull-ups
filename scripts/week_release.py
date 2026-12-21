"""Publish a prepared week commit and verify its GitHub Pages deployment."""

import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import quote


REPOSITORY = "colzphml/push_pull-ups"
PAGES_URL = "https://colzphml.github.io/push_pull-ups/"
ORIGIN_URLS = {
    f"https://github.com/{REPOSITORY}{suffix}" for suffix in ("", ".git")
} | {
    f"{host}{REPOSITORY}{suffix}"
    for host in ("git@github.com:", "ssh://git@github.com/")
    for suffix in ("", ".git")
}
PAGES_TIMEOUT = 300
POLL_INTERVAL = 5
REQUEST_TIMEOUT = 15
SHA = re.compile(r"[0-9a-f]{40}")
WEEK_PATH = re.compile(r"weeks/[0-9]{4}/week_([0-9]{4}-[0-9]{2}-[0-9]{2})\.html")
LOG_PATH = re.compile(r"history/log/[0-9]{4}-[0-9]{2}-[0-9]{2}\.json")


def _week_date(week_file: str) -> str:
    match = WEEK_PATH.fullmatch(week_file)
    if not match:
        raise RuntimeError("Неверный путь HTML недели.")
    return match[1]


def _run(root: Path, *args: str, timeout: float) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1")
    try:
        return subprocess.run(
            args, cwd=root, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
        )
    except FileNotFoundError:
        raise RuntimeError(f"Команда {args[0]} недоступна.") from None


def _git(
    root: Path, *args: str, timeout: float = 15, error: str | None = None,
) -> bytes:
    try:
        result = _run(root, "git", *args, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(error or f"Истекло время Git ({args[0]}).") from None
    if result.returncode:
        raise RuntimeError(error or f"Ошибка Git ({args[0]}).")
    return result.stdout


def _resolve(root: Path, commit: str) -> str:
    return _git(root, "rev-parse", "--verify", "--end-of-options", f"{commit}^{{commit}}",
                error="Не удалось найти коммит в локальном Git.").decode("ascii").strip()


def _require_clean_main(root: Path) -> None:
    if _git(root, "branch", "--show-current").strip() != b"main":
        raise RuntimeError("Для публикации нужна локальная ветка main.")
    if _git(root, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none"):
        raise RuntimeError("В Git есть незакоммиченные изменения отслеживаемых файлов.")
    for state in ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
        git_path = _git(root, "rev-parse", "--path-format=absolute", "--git-path", state)
        if Path(os.fsdecode(git_path.rstrip(b"\n"))).exists():
            raise RuntimeError("Сначала заверши текущую операцию Git.")


def _require_release_commit(root: Path, commit: str, paths: tuple[str, ...]) -> None:
    parents = _git(root, "rev-list", "--parents", "-n", "1", commit).split()
    changed = _git(root, "diff-tree", "--no-commit-id", "--name-only",
                   "--no-renames", "-r", "-z", commit).split(b"\0")
    if len(parents) != 2 or set(filter(None, changed)) != {os.fsencode(path) for path in paths}:
        raise RuntimeError("Коммит недели должен менять ровно HTML недели, index.html и history/training.db.")
    _git(root, "diff", "--check", f"{commit}^", commit, "--", *paths,
         error="git diff --check обнаружил ошибки в коммите недели.")


def _tree_entries(root: Path, commit: str, paths: tuple[str, ...]) -> bytes:
    return _git(root, "--literal-pathspecs", "ls-tree", "--full-tree", "-z", commit, "--", *paths)


def _tracker_snapshot(root: Path, commit: str, previous_log: str | None) -> bytes:
    if previous_log is None:
        return b""
    if not LOG_PATH.fullmatch(previous_log):
        raise RuntimeError("Неверный путь журнала прошлой недели.")
    entry = _tree_entries(root, commit, (previous_log,))
    checkout = root / previous_log
    if any(path.is_symlink() for path in (checkout, checkout.parent, checkout.parent.parent)):
        raise RuntimeError("Путь журнала прошлой недели содержит символическую ссылку.")
    if not entry and not checkout.exists():
        return b""
    if not entry.startswith(b"100644 blob ") or not checkout.is_file():
        raise RuntimeError("Журнал прошлой недели в рабочем дереве не совпадает с коммитом.")
    if checkout.read_bytes() != _git(root, "show", f"{commit}:{previous_log}"):
        raise RuntimeError("Журнал прошлой недели в рабочем дереве не совпадает с коммитом.")
    return entry


def publish_week(root: Path, week_file: str, previous_log: str | None) -> str:
    """Rebase and push one prepared release, then check the live pages."""
    date = _week_date(week_file)
    paths = (week_file, "index.html", "history/training.db")
    try:
        _require_clean_main(root)
        for flags in ((), ("--push",)):
            urls = _git(root, "remote", "get-url", "--all", *flags, "origin").decode(
                "ascii", errors="replace",
            ).splitlines()
            if len(urls) != 1 or urls[0] not in ORIGIN_URLS:
                raise RuntimeError("origin должен указывать на GitHub-репозиторий push_pull-ups.")
        initial = _resolve(root, "HEAD")
        _require_release_commit(root, initial, paths)
        upstream = _resolve(root, "refs/remotes/origin/main")
        ahead = _git(root, "rev-list", "--count", f"{upstream}..{initial}").strip()
        if ahead == b"0":
            raise RuntimeError(f"Коммит уже в origin/main. Запусти pages {date} --commit {initial}.")
        if ahead != b"1":
            raise RuntimeError("Для публикации нужен один локальный коммит недели поверх origin/main.")
        before = _tree_entries(root, initial, paths)
        if len(before.split(b"\0")) != len(paths) + 1 or any(
            not entry.startswith(b"100644 blob ")
            for entry in before.split(b"\0")[:-1]
        ):
            raise RuntimeError("В коммите недели нужны три обычных файла.")
        log_before = _tracker_snapshot(root, initial, previous_log)

        _git(root, "-c", "rebase.updateRefs=false", "pull", "--rebase", "--no-autostash",
             "origin", "main",
             timeout=120, error="Не удалось выполнить git pull --rebase origin main. Проверь git status.")
        _require_clean_main(root)
        commit = _resolve(root, "HEAD")
        if _tracker_snapshot(root, commit, previous_log) != log_before:
            raise RuntimeError("После rebase изменился журнал прошлой недели. Сверь факт и собери коммит заново.")
        if _tree_entries(root, commit, paths) != before:
            raise RuntimeError("После rebase изменились файлы недели. Проверь их перед повторной публикацией.")
        upstream = _resolve(root, "refs/remotes/origin/main")
        if upstream != _resolve(root, "FETCH_HEAD"):
            raise RuntimeError("Ссылка origin/main не совпадает с результатом git pull.")
        if upstream == commit:
            raise RuntimeError(f"Коммит уже в origin/main. Запусти pages {date} --commit {commit}.")
        _require_release_commit(root, commit, paths)
        if _resolve(root, f"{commit}^") != upstream:
            raise RuntimeError("После rebase нужен ровно один коммит недели поверх origin/main.")
    except (RuntimeError, OSError) as exc:
        raise RuntimeError(f"Команда push не запускалась. {exc}") from None

    recovery = f"python3 scripts/make_week.py pages {date} --commit {commit}"
    try:
        _git(root, "push", "--no-follow-tags", "--recurse-submodules=no", "origin",
             f"{commit}:refs/heads/main", timeout=120, error="Git не подтвердил отправку.")
    except (RuntimeError, OSError, KeyboardInterrupt):
        raise RuntimeError(
            f"Отправка {commit} не подтверждена. Проверь результат командой {recovery}."
        ) from None

    print(f"Коммит {commit} отправлен. Проверяю GitHub Pages.", flush=True)
    try:
        return verify_publication(root, week_file, commit)
    except (RuntimeError, OSError, KeyboardInterrupt) as exc:
        reason = str(exc) or "Ожидание Pages прервано."
        raise RuntimeError(f"Коммит {commit} отправлен. {reason} Повтори проверку командой {recovery}.") from None


def _network(root: Path, deadline: float, *args: str) -> bytes | None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    try:
        result = _run(root, *args, timeout=min(remaining, REQUEST_TIMEOUT))
    except subprocess.TimeoutExpired:
        return None
    return result.stdout if result.returncode == 0 else None


def _api(root: Path, deadline: float, endpoint: str, *args: str) -> bytes | None:
    return _network(root, deadline, "gh", "api", "--hostname", "github.com",
                    f"repos/{REPOSITORY}/{endpoint}", *args)


def _accept_build(
    root: Path, deadline: float, commit: str, build: str, expected: dict[str, bytes],
) -> bool:
    if build == commit:
        return True
    status = _api(root, deadline, f"compare/{commit}...{build}?per_page=1", "--jq", ".status")
    if status is None or status.strip() != b"ahead":
        return False
    return all(
        _api(root, deadline, f"contents/{quote(path)}?ref={build}",
             "-H", "Accept: application/vnd.github.raw+json") == content
        for path, content in expected.items()
    )


def verify_publication(root: Path, week_file: str, commit: str) -> str:
    """Check a commit against the Pages build and both served files without writing to Git."""
    _week_date(week_file)
    commit = _resolve(root, commit)
    expected = {
        path: _git(root, "show", f"{commit}:{path}", error="В коммите отсутствует нужная страница.")
        for path in ("index.html", week_file)
    }
    deadline = time.monotonic() + PAGES_TIMEOUT
    accepted_build = None
    detail = "GitHub API не подтвердил сборку Pages."
    while time.monotonic() < deadline:
        result = _api(root, deadline, "pages/builds/latest", "--jq", '[.status,.commit] | @tsv')
        fields = result.decode("ascii", errors="replace").split() if result else []
        if len(fields) == 2 and SHA.fullmatch(fields[1]):
            status, build = fields
            if status == "errored" and build == commit:
                raise RuntimeError(f"Сборка Pages для {commit} завершилась с ошибкой.")
            if status == "built" and (
                build == accepted_build or _accept_build(root, deadline, commit, build, expected)
            ):
                accepted_build = build
                cache_buster = time.time_ns()
                detail = "Сервер Pages ещё не вернул обе страницы с ожидаемыми байтами и HTTP 200."
                for path, content in expected.items():
                    served = _network(
                        root, deadline, "curl", "--disable", "--silent", "--max-time",
                        str(REQUEST_TIMEOUT), "--proto", "=https", "--write-out", "%{http_code}",
                        f"{PAGES_URL}{quote(path)}?verify={build}-{cache_buster}",
                    )
                    if served != content + b"200":
                        break
                else:
                    return f"Pages {build}. Обе страницы вернули HTTP 200 и совпали с коммитом {commit}."
            else:
                detail = "Последняя сборка Pages ещё не подтверждает выбранный коммит."
        time.sleep(max(0, min(POLL_INTERVAL, deadline - time.monotonic())))
    raise RuntimeError(f"Проверка Pages для {commit} заняла {PAGES_TIMEOUT} с. {detail}")
