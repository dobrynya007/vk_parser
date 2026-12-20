import getpass
import os
import re
import time
from urllib.parse import unquote
from api import vk_api
from config import SESSION_FILE


def has_session() -> bool:
    """Проверяет наличие локального файла сессии."""
    return os.path.isfile(SESSION_FILE)


def clear_session() -> bool:
    """Удаляет файл с cookies и данными сессии."""
    if has_session():
        os.remove(SESSION_FILE)
        print(f"Сохранённая сессия ({SESSION_FILE}) удалена.")
        return True
    print("Сохранённой сессии не найдено — очищать нечего.")
    return False


def check_user_tok(tok: str, host: str) -> bool:
    """Проверяет, что токен пользовательский, а не гостевой."""
    try:
        data = vk_api("users.get", {}, tok, host)
        return isinstance(data, list) and len(data) > 0
    except Exception:
        return False


def watch_tokens(page, cands: list, seen: set):
    """Ловит access_token из сетевых запросов и ответов страницы."""
    def push(tok: str, host: str):
        if tok and tok not in seen:
            seen.add(tok)
            cands.append((tok, host))

    def on_req(req):
        if "api.vk.com/method/" in req.url or "api.vk.ru/method/" in req.url:
            raw = (req.url or "") + "&" + (req.post_data or "")
            m = re.search(r"access_token=([^&]+)", raw)
            if m:
                host = "api.vk.ru" if "api.vk.ru" in req.url else "api.vk.com"
                push(unquote(m.group(1)), host)

    def on_resp(resp):
        if "web_token" in resp.url:
            try:
                tok = resp.json().get("data", {}).get("access_token")
                if tok:
                    host = "api.vk.ru" if "vk.ru" in resp.url else "api.vk.com"
                    push(tok, host)
            except Exception:
                pass

    page.on("request", on_req)
    page.on("response", on_resp)


def tok_from_session() -> tuple[str, str] | None:
    """Пытается взять токен в фоне по сохранённым cookies."""
    if not has_session():
        return None

    from playwright.sync_api import sync_playwright

    print("Пробую получить токен по сохранённой сессии в фоновом режиме...")
    cands = []
    seen = set()

    try:
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True)
            ctx = br.new_context(storage_state=SESSION_FILE)
            page = ctx.new_page()

            watch_tokens(page, cands, seen)
            page.goto("https://vk.com/feed", wait_until="domcontentloaded", timeout=20000)

            end = time.time() + 12
            while time.time() < end:
                page.wait_for_timeout(300)
                if any(x in page.url for x in ("/login", "id.vk.")):
                    br.close()
                    return None

                while cands:
                    tok, host = cands.pop(0)
                    if check_user_tok(tok, host):
                        ctx.storage_state(path=SESSION_FILE)
                        br.close()
                        print("Сессия активна, токен получен без открытия браузера!")
                        return tok, host

            br.close()
    except Exception as err:
        print(f"Не удалось использовать сохранённую сессию: {err}")

    return None


def tok_manual(save: bool = False) -> tuple[str, str]:
    """Открывает браузер для входа и при желании сохраняет cookies."""
    from playwright.sync_api import sync_playwright

    cands = []
    seen = set()

    with sync_playwright() as p:
        br = p.chromium.launch(headless=False)
        ctx = br.new_context()
        page = ctx.new_page()

        page.goto("https://vk.com", wait_until="domcontentloaded")
        print("\n1. Войди в свой аккаунт ВК в открывшемся окне.")
        input("2. Когда откроется лента/страница, вернись сюда и нажми Enter...")

        watch_tokens(page, cands, seen)
        page.goto("https://vk.com/feed", wait_until="domcontentloaded")
        print("Ловлю временный токен сессии (если за 5 сек не поймает — чуть пролистни ленту)...")

        while True:
            page.wait_for_timeout(300)
            while cands:
                tok, host = cands.pop(0)
                if check_user_tok(tok, host):
                    if save:
                        ctx.storage_state(path=SESSION_FILE)
                        print(f"Сессия сохранена в '{SESSION_FILE}' (очистка: --logout или через меню).")
                    else:
                        print("Токен получен (в файл не сохраняется).")
                    br.close()
                    return tok, host


def get_tok(cfg: dict) -> tuple[str, str]:
    """Меню выбора способа авторизации."""
    mode = cfg["mode"]
    svc_ok = mode != "feed" and cfg.get("album_id") != "saved"

    while True:
        saved = has_session()
        print("\n=== Авторизация ===")

        opts = {}
        n = 1

        if saved:
            print(f"{n}. Использовать сохранённую сессию ({SESSION_FILE}) [Enter]")
            opts[str(n)] = "saved"
            dfl = str(n)
            n += 1
        else:
            dfl = "1"

        hint = " [Enter]" if not saved else ""
        print(f"{n}. Войти через браузер{hint}")
        opts[str(n)] = "browser"
        n += 1

        if svc_ok:
            print(f"{n}. Ввести сервисный ключ доступа (без браузера, только открытые страницы)")
            opts[str(n)] = "service"
            n += 1
        else:
            print("   (Сервисный ключ недоступен для личной ленты и «Сохранённых фото»)")

        if saved:
            print(f"{n}. Очистить сохранённую сессию (выйти из аккаунта)")
            opts[str(n)] = "clear"

        pick = input("Выбери вариант: ").strip() or dfl
        act = opts.get(pick)

        if act == "clear":
            clear_session()
            continue

        if act == "saved":
            res = tok_from_session()
            if res:
                return res
            print("Сохранённая сессия истекла или недействительна. Удаляю старую и открываю браузер...")
            clear_session()
            return tok_manual(save=True)

        if act == "browser":
            ans = input("Сохранить cookies для следующих запусков без входа? (y/N): ").strip().lower()
            return tok_manual(save=ans in ("y", "yes", "д", "да"))

        if act == "service":
            env_tok = os.environ.get("VK_SERVICE_TOKEN", "").strip()
            if env_tok:
                ans = input("Найден ключ в переменной VK_SERVICE_TOKEN. Использовать его? [Y/n]: ").strip().lower()
                if ans in ("", "y", "yes", "д", "да"):
                    print("Используется сервисный ключ из VK_SERVICE_TOKEN (браузер не запускается).")
                    return env_tok, "api.vk.com"

            tok = getpass.getpass("Вставь сервисный ключ доступа (ввод скрыт) и нажми Enter: ").strip()
            if not tok:
                print("Ключ не введён, попробуй снова.")
                continue
            print("Сервисный ключ принят (в файл не сохраняется, браузер не запускается).")
            return tok, "api.vk.com"

        print("Неверный выбор, введи номер пункта.")
