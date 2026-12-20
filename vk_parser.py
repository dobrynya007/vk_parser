import getpass
import os
import re
import sys
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlparse, parse_qs
import requests
from playwright.sync_api import sync_playwright

WORKERS = 6  # оптимально, чтобы сервер ВК не разрывал соединение
API_VERSION = "5.199"
SESSION_FILE = ".vk_session.json"

SIZE_PRIORITY = {
    "s": 1, "m": 2, "o": 3, "p": 4, "q": 5,
    "r": 6, "x": 7, "y": 8, "z": 9, "w": 10,
}

SPECIAL_ALBUMS = {
    "0": "profile",  # фото профиля
    "00": "wall",    # фото со стены
    "000": "saved",  # сохранённые фото
}


def has_saved_session() -> bool:
    """Проверяет, есть ли на диске файл с сохранённой сессией."""
    return os.path.isfile(SESSION_FILE)


def clear_session() -> bool:
    """Удаляет локальный файл с cookies и данными сессии."""
    if has_saved_session():
        os.remove(SESSION_FILE)
        print(f"Сохранённая сессия ({SESSION_FILE}) удалена.")
        return True
    print("Сохранённой сессии не найдено — очищать нечего.")
    return False


def parse_vk_url(url: str) -> dict:
    """Определяет режим работы и параметры по ссылке ВК."""
    raw = url.strip()
    if not raw:
        raise ValueError("Ссылка не может быть пустой.")

    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "https://" + raw

    parsed = urlparse(raw)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]
    if host not in ("vk.com", "vk.ru"):
        raise ValueError("Нужна ссылка на vk.com или vk.ru.")

    path = parsed.path.strip("/")
    query = parse_qs(parsed.query)

    # 1. Конкретный пост (?w=wall-123_456 или /wall-123_456)
    w_param = query.get("w", [""])[0]
    post_match = re.search(r"wall(-?\d+_\d+)", w_param) or re.match(r"^wall(-?\d+_\d+)$", path)
    if post_match:
        post_id = post_match.group(1)
        return {
            "mode": "post",
            "post_id": post_id,
            "default_dir": f"vk_post_{post_id.replace('-', 'club_')}",
        }

    # 2. Альбом (/album-123_00 или ?z=album...)
    album_match = re.search(r"album(-?\d+)_(\d+)", raw)
    if album_match:
        owner_id = int(album_match.group(1))
        raw_album_id = album_match.group(2)
        album_id = SPECIAL_ALBUMS.get(raw_album_id, raw_album_id)
        default_rev = 1 if query.get("rev", ["0"])[0] == "1" else 0
        return {
            "mode": "album",
            "owner_id": owner_id,
            "album_id": album_id,
            "default_rev": default_rev,
            "default_dir": f"vk_album_{abs(owner_id)}_{album_id}",
        }

    # 3. Личная новостная лента (/feed)
    first_segment = path.split("/")[0] if path else ""
    if first_segment == "feed":
        return {
            "mode": "feed",
            "default_dir": "vk_feed",
        }

    # 4. Стена сообщества или профиля (/shortname, /club123, /public123, /id123, /wall-123)
    if not first_segment:
        raise ValueError(
            "Не удалось распознать ссылку. Примеры: альбом, паблик/профиль, пост или vk.com/feed"
        )

    wall_id_match = re.match(r"^wall(-?\d+)$", first_segment)
    if wall_id_match:
        owner_id = int(wall_id_match.group(1))
        return {
            "mode": "wall",
            "owner_id": owner_id,
            "screen_name": None,
            "default_dir": f"vk_wall_{abs(owner_id)}",
        }

    group_match = re.match(r"^(?:club|public|event)(\d+)$", first_segment)
    if group_match:
        owner_id = -int(group_match.group(1))
        return {
            "mode": "wall",
            "owner_id": owner_id,
            "screen_name": None,
            "default_dir": f"vk_wall_{group_match.group(1)}",
        }

    user_match = re.match(r"^id(\d+)$", first_segment)
    if user_match:
        owner_id = int(user_match.group(1))
        return {
            "mode": "wall",
            "owner_id": owner_id,
            "screen_name": None,
            "default_dir": f"vk_wall_id{owner_id}",
        }

    return {
        "mode": "wall",
        "owner_id": None,
        "screen_name": first_segment,
        "default_dir": f"vk_wall_{first_segment}",
    }


def ask_settings() -> dict:
    """Разово запрашивает параметры запуска в терминале."""
    print("=== Настройка запуска ===")
    print("Поддерживаются ссылки на: альбом, стену паблика/профиля, отдельный пост или vk.com/feed")
    if has_saved_session():
        print(f"Активна сохранённая сессия ({SESSION_FILE}). Для очистки введи 'logout' или запусти с флагом --logout.")
    print()

    mode_labels = {
        "album": "Альбом",
        "wall": "Стена сообщества/профиля",
        "post": "Отдельный пост",
        "feed": "Личная новостная лента",
    }

    while True:
        raw_url = input("1. Вставь ссылку ВК: ").strip()
        if raw_url.lower() == "logout":
            clear_session()
            print()
            continue
        try:
            target = parse_vk_url(raw_url)
            break
        except ValueError as e:
            print(f"   Ошибка: {e}\n")

    mode = target["mode"]
    print(f"   Определён режим: {mode_labels[mode]}")

    step = 2
    max_photos = None
    rev = 1

    if mode == "feed":
        while True:
            raw_limit = input(f"{step}. Сколько фото скачать из ленты? [Enter = 100]: ").strip()
            if not raw_limit:
                max_photos = 100
                break
            if raw_limit.isdigit() and int(raw_limit) > 0:
                max_photos = int(raw_limit)
                break
            print("   Введи положительное число или нажми Enter.")
        step += 1
    elif mode in ("album", "wall"):
        while True:
            raw_limit = input(f"{step}. Сколько фото скачать? (число или Enter — все): ").strip()
            if not raw_limit:
                max_photos = None
                break
            if raw_limit.isdigit() and int(raw_limit) > 0:
                max_photos = int(raw_limit)
                break
            print("   Введи положительное число или просто нажми Enter.")
        step += 1

    if mode == "album":
        default_rev = target["default_rev"]
        while True:
            raw_rev = input(
                f"{step}. Порядок (1 — сначала новые, 0 — сначала старые) [Enter = {default_rev}]: "
            ).strip()
            if not raw_rev:
                rev = default_rev
                break
            if raw_rev in ("0", "1"):
                rev = int(raw_rev)
                break
            print("   Введи 1, 0 или просто нажми Enter.")
        step += 1

    default_dir = target["default_dir"]
    save_dir = input(f"{step}. Папка для сохранения [Enter = {default_dir}]: ").strip() or default_dir

    target["max_photos"] = max_photos
    target["rev"] = rev
    target["save_dir"] = save_dir
    return target


def vk_api(method: str, params: dict, token: str, api_host: str):
    """Выполняет запрос к VK API и проверяет наличие ошибок."""
    url = f"https://{api_host}/method/{method}"
    payload = {**params, "access_token": token, "v": API_VERSION}
    resp = requests.post(url, data=payload, timeout=15).json()
    if "error" in resp:
        raise RuntimeError(f"Ошибка VK API ({method}): {resp['error']['error_msg']}")
    return resp["response"]


def is_valid_user_token(token: str, api_host: str) -> bool:
    """Проверяет, что перехваченный токен принадлежит аккаунту, а не гостю."""
    try:
        data = vk_api("users.get", {}, token, api_host)
        return isinstance(data, list) and len(data) > 0
    except Exception:
        return False


def attach_token_listeners(page, candidates: list, seen_tokens: set):
    """Подключает перехват токена из сетевых запросов и ответов браузера."""
    def add_candidate(token: str, api_host: str):
        if token and token not in seen_tokens:
            seen_tokens.add(token)
            candidates.append((token, api_host))

    def on_request(request):
        if "api.vk.com/method/" in request.url or "api.vk.ru/method/" in request.url:
            raw = (request.url or "") + "&" + (request.post_data or "")
            match = re.search(r"access_token=([^&]+)", raw)
            if match:
                host = "api.vk.ru" if "api.vk.ru" in request.url else "api.vk.com"
                add_candidate(unquote(match.group(1)), host)

    def on_response(response):
        if "web_token" in response.url:
            try:
                token = response.json().get("data", {}).get("access_token")
                if token:
                    host = "api.vk.ru" if "vk.ru" in response.url else "api.vk.com"
                    add_candidate(token, host)
            except Exception:
                pass

    page.on("request", on_request)
    page.on("response", on_response)


def grab_token_from_saved_session() -> tuple[str, str] | None:
    """Пытается получить токен в фоне (headless), используя сохранённые cookies."""
    if not has_saved_session():
        return None

    print("Пробую получить токен по сохранённой сессии в фоновом режиме...")
    candidates = []
    seen_tokens = set()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=SESSION_FILE)
            page = context.new_page()

            attach_token_listeners(page, candidates, seen_tokens)
            page.goto("https://vk.com/feed", wait_until="domcontentloaded", timeout=20000)

            deadline = time.time() + 12
            while time.time() < deadline:
                page.wait_for_timeout(300)

                if any(marker in page.url for marker in ("/login", "id.vk.")):
                    browser.close()
                    return None

                while candidates:
                    cand_token, cand_host = candidates.pop(0)
                    if is_valid_user_token(cand_token, cand_host):
                        context.storage_state(path=SESSION_FILE)
                        browser.close()
                        print("Сессия активна, токен получен без открытия браузера!")
                        return cand_token, cand_host

            browser.close()
    except Exception as e:
        print(f"Не удалось использовать сохранённую сессию: {e}")

    return None


def grab_web_token_manual(save_session: bool = False) -> tuple[str, str]:
    """Открывает браузер для ручного входа и при желании сохраняет cookies."""
    candidates = []
    seen_tokens = set()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()

        page.goto("https://vk.com", wait_until="domcontentloaded")
        print("\n1. Войди в свой аккаунт ВК в открывшемся окне.")
        input("2. Когда откроется лента/страница, вернись сюда и нажми Enter...")

        attach_token_listeners(page, candidates, seen_tokens)
        page.goto("https://vk.com/feed", wait_until="domcontentloaded")
        print("Ловлю временный токен сессии (если за 5 сек не поймает — чуть пролистни ленту)...")

        while True:
            page.wait_for_timeout(300)
            while candidates:
                cand_token, cand_host = candidates.pop(0)
                if is_valid_user_token(cand_token, cand_host):
                    if save_session:
                        context.storage_state(path=SESSION_FILE)
                        print(f"Сессия сохранена в '{SESSION_FILE}' (очистка: --logout или через меню).")
                    else:
                        print("Токен получен (в файл не сохраняется).")
                    browser.close()
                    return cand_token, cand_host


def get_auth_token(settings: dict) -> tuple[str, str]:
    """Предлагает выбрать способ авторизации: сохранённая сессия, браузер или сервисный ключ."""
    mode = settings["mode"]
    service_allowed = mode != "feed" and settings.get("album_id") != "saved"

    while True:
        saved = has_saved_session()
        print("\n=== Авторизация ===")

        options = {}
        num = 1

        if saved:
            print(f"{num}. Использовать сохранённую сессию ({SESSION_FILE}) [Enter]")
            options[str(num)] = "saved"
            default_choice = str(num)
            num += 1
        else:
            default_choice = "1"

        browser_hint = " [Enter]" if not saved else ""
        print(f"{num}. Войти через браузер{browser_hint}")
        options[str(num)] = "browser"
        num += 1

        if service_allowed:
            print(f"{num}. Ввести сервисный ключ доступа (без браузера, только открытые страницы)")
            options[str(num)] = "service"
            num += 1
        else:
            print("   (Сервисный ключ недоступен для личной ленты и «Сохранённых фото»)")

        if saved:
            print(f"{num}. Очистить сохранённую сессию (выйти из аккаунта)")
            options[str(num)] = "clear"

        choice = input("Выбери вариант: ").strip() or default_choice
        action = options.get(choice)

        if action == "clear":
            clear_session()
            continue

        if action == "saved":
            result = grab_token_from_saved_session()
            if result:
                return result
            print("Сохранённая сессия истекла или недействительна. Удаляю старую и открываю браузер...")
            clear_session()
            return grab_web_token_manual(save_session=True)

        if action == "browser":
            save_ans = input("Сохранить cookies для следующих запусков без входа? (y/N): ").strip().lower()
            save_session = save_ans in ("y", "yes", "д", "да")
            return grab_web_token_manual(save_session=save_session)

        if action == "service":
            env_token = os.environ.get("VK_SERVICE_TOKEN", "").strip()
            if env_token:
                use_env = input("Найден ключ в переменной VK_SERVICE_TOKEN. Использовать его? [Y/n]: ").strip().lower()
                if use_env in ("", "y", "yes", "д", "да"):
                    print("Используется сервисный ключ из VK_SERVICE_TOKEN (браузер не запускается).")
                    return env_token, "api.vk.com"

            token = getpass.getpass("Вставь сервисный ключ доступа (ввод скрыт) и нажми Enter: ").strip()
            if not token:
                print("Ключ не введён, попробуй снова.")
                continue
            print("Сервисный ключ принят (в файл не сохраняется, браузер не запускается).")
            return token, "api.vk.com"

        print("Неверный выбор, введи номер пункта.")


def resolve_owner_id(screen_name: str, token: str, api_host: str) -> int:
    """Преобразует короткое имя паблика или профиля в числовой owner_id."""
    data = vk_api("utils.resolveScreenName", {"screen_name": screen_name}, token, api_host)
    if not data or not isinstance(data, dict) or "object_id" not in data:
        raise RuntimeError(f"Не удалось найти страницу или сообщество '{screen_name}'.")
    obj_id = int(data["object_id"])
    return -obj_id if data.get("type") in ("group", "page", "event") else obj_id


def extract_photos_from_post(post: dict) -> list[dict]:
    """Достаёт все фотографии из поста и вложенных репостов."""
    photos = []
    for att in post.get("attachments", []):
        if att.get("type") == "photo" and att.get("photo", {}).get("sizes"):
            photos.append(att["photo"])
    for repost in post.get("copy_history", []):
        photos.extend(extract_photos_from_post(repost))
    return photos


def get_album_photos(
    owner_id: int,
    album_id: str,
    rev: int,
    max_photos: int | None,
    token: str,
    api_host: str,
) -> list[dict]:
    """Собирает ссылки на фотографии из альбома через photos.get."""
    all_items = []
    seen_ids = set()
    offset = 0
    batch_size = 1000
    checked_huge = False

    while True:
        need = batch_size
        if max_photos:
            remaining = max_photos - len(all_items)
            if remaining <= 0:
                break
            need = min(batch_size, remaining)

        data = vk_api(
            "photos.get",
            {
                "owner_id": owner_id,
                "album_id": album_id,
                "rev": rev,
                "count": need,
                "offset": offset,
            },
            token,
            api_host,
        )

        items = data["items"]
        total_count = data["count"]

        if not checked_huge and max_photos is None and total_count > 1000:
            checked_huge = True
            answer = input(
                f"\nВ альбоме {total_count} фото. Введи лимит (число) или нажми Enter, чтобы скачать все: "
            ).strip()
            if answer.isdigit() and int(answer) > 0:
                max_photos = int(answer)

        for item in items:
            pid = str(item["id"])
            if pid not in seen_ids and item.get("sizes"):
                seen_ids.add(pid)
                all_items.append(item)
                if max_photos and len(all_items) >= max_photos:
                    break

        print(f"Собрано ссылок: {len(all_items)} из {total_count}")

        offset += len(items)
        if offset >= total_count or not items:
            break
        if max_photos and len(all_items) >= max_photos:
            break

        time.sleep(0.35)

    return all_items


def get_wall_photos(
    owner_id: int,
    max_photos: int | None,
    token: str,
    api_host: str,
) -> list[dict]:
    """Собирает фотографии из постов на стене сообщества или профиля через wall.get."""
    all_photos = []
    seen_ids = set()
    offset = 0
    batch_size = 100
    checked_huge = False

    while True:
        data = vk_api(
            "wall.get",
            {
                "owner_id": owner_id,
                "count": batch_size,
                "offset": offset,
            },
            token,
            api_host,
        )

        posts = data["items"]
        total_posts = data["count"]

        if not checked_huge and max_photos is None and total_posts > 300:
            checked_huge = True
            answer = input(
                f"\nНа стене {total_posts} постов. Введи лимит фото (число) или нажми Enter, чтобы скачать все: "
            ).strip()
            if answer.isdigit() and int(answer) > 0:
                max_photos = int(answer)

        for post in posts:
            for photo in extract_photos_from_post(post):
                pid = str(photo["id"])
                if pid not in seen_ids:
                    seen_ids.add(pid)
                    all_photos.append(photo)
                    if max_photos and len(all_photos) >= max_photos:
                        break
            if max_photos and len(all_photos) >= max_photos:
                break

        offset += len(posts)
        print(f"Просмотрено постов: {min(offset, total_posts)}/{total_posts} | найдено фото: {len(all_photos)}")

        if offset >= total_posts or not posts:
            break
        if max_photos and len(all_photos) >= max_photos:
            break

        time.sleep(0.35)

    return all_photos


def get_post_photos(post_id: str, token: str, api_host: str) -> list[dict]:
    """Собирает все фотографии из одного конкретного поста через wall.getById."""
    data = vk_api("wall.getById", {"posts": post_id}, token, api_host)
    posts = data["items"] if isinstance(data, dict) else data

    all_photos = []
    seen_ids = set()
    for post in posts:
        for photo in extract_photos_from_post(post):
            pid = str(photo["id"])
            if pid not in seen_ids:
                seen_ids.add(pid)
                all_photos.append(photo)

    print(f"Найдено фото в посте: {len(all_photos)}")
    return all_photos


def get_feed_photos(max_photos: int, token: str, api_host: str) -> list[dict]:
    """Собирает фотографии из личной новостной ленты через newsfeed.get."""
    all_photos = []
    seen_ids = set()
    start_from = None
    scanned_posts = 0

    while len(all_photos) < max_photos:
        params = {"filters": "post", "count": 100}
        if start_from:
            params["start_from"] = start_from

        data = vk_api("newsfeed.get", params, token, api_host)
        posts = data.get("items", [])
        if not posts:
            break

        scanned_posts += len(posts)
        for post in posts:
            for photo in extract_photos_from_post(post):
                pid = str(photo["id"])
                if pid not in seen_ids:
                    seen_ids.add(pid)
                    all_photos.append(photo)
                    if len(all_photos) >= max_photos:
                        break
            if len(all_photos) >= max_photos:
                break

        print(f"Просмотрено постов в ленте: {scanned_posts} | найдено фото: {len(all_photos)}/{max_photos}")

        start_from = data.get("next_from")
        if not start_from:
            break

        time.sleep(0.35)

    return all_photos


def download_photos(items: list[dict], save_dir: str):
    """Скачивает фото в несколько потоков с защитой от повторов по photo_id и автоповтором."""
    if not items:
        print("Фотографии для скачивания не найдены.")
        return

    os.makedirs(save_dir, exist_ok=True)

    existing_ids = set()
    for filename in os.listdir(save_dir):
        match = re.search(r"photo_(\d+)\.jpg$", filename)
        if match:
            existing_ids.add(match.group(1))

    if existing_ids:
        print(f"В папке уже найдено {len(existing_ids)} фото — дубликаты будут пропущены.")

    total = len(items)
    downloaded = 0
    skipped = 0
    failed = 0
    lock = threading.Lock()
    headers = {"User-Agent": "Mozilla/5.0"}

    def worker(task):
        nonlocal downloaded, skipped, failed
        i, photo = task
        photo_id = str(photo["id"])

        if photo_id in existing_ids:
            with lock:
                skipped += 1
            return

        best_size = max(
            photo["sizes"],
            key=lambda s: (s["width"] * s["height"], SIZE_PRIORITY.get(s.get("type", ""), 0)),
        )
        img_url = best_size["url"]
        file_path = os.path.join(save_dir, f"{i:05d}_photo_{photo_id}.jpg")

        for attempt in range(3):
            try:
                resp = requests.get(img_url, headers=headers, timeout=20)
                resp.raise_for_status()
                with open(file_path, "wb") as f:
                    f.write(resp.content)
                with lock:
                    downloaded += 1
                    existing_ids.add(photo_id)
                    processed = downloaded + skipped + failed
                    if total <= 50 or processed % 25 == 0 or processed == total:
                        print(
                            f"Прогресс: {processed}/{total} "
                            f"(скачано: {downloaded}, пропущено: {skipped}, ошибок: {failed})"
                        )
                return
            except Exception as e:
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                else:
                    with lock:
                        failed += 1
                    print(f"[{i}/{total}] Не удалось скачать после 3 попыток: {e}")

    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        executor.map(worker, enumerate(items, start=1))

    print(f"Итог: скачано {downloaded}, пропущено {skipped}, ошибок {failed}.")


def main():
    if any(arg in ("--logout", "--clear-session") for arg in sys.argv[1:]):
        clear_session()
        return

    settings = ask_settings()
    token, api_host = get_auth_token(settings)

    start = time.time()
    mode = settings["mode"]

    if mode == "album":
        photos = get_album_photos(
            owner_id=settings["owner_id"],
            album_id=settings["album_id"],
            rev=settings["rev"],
            max_photos=settings["max_photos"],
            token=token,
            api_host=api_host,
        )
    elif mode == "wall":
        owner_id = settings["owner_id"]
        if owner_id is None:
            owner_id = resolve_owner_id(settings["screen_name"], token, api_host)
        photos = get_wall_photos(
            owner_id=owner_id,
            max_photos=settings["max_photos"],
            token=token,
            api_host=api_host,
        )
    elif mode == "post":
        photos = get_post_photos(
            post_id=settings["post_id"],
            token=token,
            api_host=api_host,
        )
    elif mode == "feed":
        photos = get_feed_photos(
            max_photos=settings["max_photos"],
            token=token,
            api_host=api_host,
        )
    else:
        raise RuntimeError(f"Неизвестный режим: {mode}")

    print(f"Запускаю загрузку {len(photos)} фото в {WORKERS} потоков в папку '{settings['save_dir']}'...")
    download_photos(photos, settings["save_dir"])
    print(f"Готово за {time.time() - start:.1f} сек.")


if __name__ == "__main__":
    main()
