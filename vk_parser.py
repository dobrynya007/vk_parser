import os
import re
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlparse, parse_qs
import requests
from playwright.sync_api import sync_playwright

WORKERS = 6  # оптимально, чтобы сервер ВК не разрывал соединение
API_VERSION = "5.199"
SIZE_PRIORITY = {
    "s": 1, "m": 2, "o": 3, "p": 4, "q": 5,
    "r": 6, "x": 7, "y": 8, "z": 9, "w": 10,
}

SPECIAL_ALBUMS = {
    "0": "profile",  # фото профиля
    "00": "wall",    # фото со стены
    "000": "saved",  # сохранённые фото
}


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
    print("=== Настройка запуска (данные нигде не сохраняются) ===")
    print("Поддерживаются ссылки на: альбом, стену паблика/профиля, отдельный пост или vk.com/feed\n")

    mode_labels = {
        "album": "Альбом",
        "wall": "Стена сообщества/профиля",
        "post": "Отдельный пост",
        "feed": "Личная новостная лента",
    }

    while True:
        raw_url = input("1. Вставь ссылку ВК: ").strip()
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


def grab_web_token() -> tuple[str, str]:
    """Открывает браузер для ручного входа и держит токен только в оперативной памяти."""
    found = {"token": None, "api_host": "api.vk.com"}

    def on_request(request):
        if found["token"]:
            return
        if "api.vk.com/method/" in request.url or "api.vk.ru/method/" in request.url:
            raw = (request.url or "") + "&" + (request.post_data or "")
            match = re.search(r"access_token=([^&]+)", raw)
            if match:
                found["token"] = unquote(match.group(1))
                found["api_host"] = "api.vk.ru" if "api.vk.ru" in request.url else "api.vk.com"

    def on_response(response):
        if found["token"]:
            return
        if "web_token" in response.url:
            try:
                token = response.json().get("data", {}).get("access_token")
                if token:
                    found["token"] = token
                    found["api_host"] = "api.vk.ru" if "vk.ru" in response.url else "api.vk.com"
            except Exception:
                pass

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()

        page.goto("https://vk.com", wait_until="domcontentloaded")
        print("\n1. Войди в свой аккаунт ВК в открывшемся окне.")
        input("2. Когда откроется лента/страница, вернись сюда и нажми Enter...")

        page.on("request", on_request)
        page.on("response", on_response)

        page.goto("https://vk.com/feed", wait_until="domcontentloaded")
        print("Ловлю временный токен сессии (если за 5 сек не поймает — чуть пролистни ленту)...")

        while not found["token"]:
            page.wait_for_timeout(300)

        browser.close()

    print("Токен получен (в файл не сохраняется). Начинаю сбор ссылок...")
    return found["token"], found["api_host"]


def vk_api(method: str, params: dict, token: str, api_host: str):
    """Выполняет запрос к VK API и проверяет наличие ошибок."""
    url = f"https://{api_host}/method/{method}"
    payload = {**params, "access_token": token, "v": API_VERSION}
    resp = requests.post(url, data=payload, timeout=15).json()
    if "error" in resp:
        raise RuntimeError(f"Ошибка VK API ({method}): {resp['error']['error_msg']}")
    return resp["response"]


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
    settings = ask_settings()
    token, api_host = grab_web_token()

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
