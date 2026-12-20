import os
import re
import time
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote
import requests
from playwright.sync_api import sync_playwright

WORKERS = 6  # оптимально, чтобы сервер ВК не разрывал соединение
SIZE_PRIORITY = {
    "s": 1, "m": 2, "o": 3, "p": 4, "q": 5,
    "r": 6, "x": 7, "y": 8, "z": 9, "w": 10,
}

SPECIAL_ALBUMS = {
    "0": "profile",  # фото профиля
    "00": "wall",    # фото со стены
    "000": "saved",  # сохранённые фото
}


def parse_album_url(url: str) -> tuple[int, str, int]:
    """Извлекает owner_id, album_id и порядок сортировки из ссылки на альбом ВК."""
    match = re.search(r"album(-?\d+)_(\d+)", url.strip())
    if not match:
        raise ValueError("Не удалось распознать ссылку. Пример: https://vk.com/album-123456_00")

    owner_id = int(match.group(1))
    raw_album_id = match.group(2)
    album_id = SPECIAL_ALBUMS.get(raw_album_id, raw_album_id)
    default_rev = 1 if re.search(r"[?&]rev=1(?:&|$)", url) else 0
    return owner_id, album_id, default_rev


def ask_settings() -> dict:
    """Разово запрашивает все параметры запуска в терминале."""
    print("=== Настройка запуска (данные нигде не сохраняются) ===\n")

    while True:
        raw_url = input("1. Вставь ссылку на альбом ВК: ").strip()
        try:
            owner_id, album_id, default_rev = parse_album_url(raw_url)
            break
        except ValueError as e:
            print(f"   Ошибка: {e}\n")

    while True:
        raw_limit = input("2. Сколько фото скачать? (число или Enter — все): ").strip()
        if not raw_limit:
            max_photos = None
            break
        if raw_limit.isdigit() and int(raw_limit) > 0:
            max_photos = int(raw_limit)
            break
        print("   Введи положительное число или просто нажми Enter.")

    while True:
        raw_rev = input(
            f"3. Порядок (1 — сначала новые, 0 — сначала старые) [Enter = {default_rev}]: "
        ).strip()
        if not raw_rev:
            rev = default_rev
            break
        if raw_rev in ("0", "1"):
            rev = int(raw_rev)
            break
        print("   Введи 1, 0 или просто нажми Enter.")

    default_dir = f"vk_album_{abs(owner_id)}_{album_id}"
    save_dir = input(f"4. Папка для сохранения [Enter = {default_dir}]: ").strip() or default_dir

    return {
        "owner_id": owner_id,
        "album_id": album_id,
        "max_photos": max_photos,
        "rev": rev,
        "save_dir": save_dir,
    }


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


def get_album_photos(
    owner_id: int,
    album_id: str,
    rev: int,
    max_photos: int | None,
    token: str,
    api_host: str,
) -> list[dict]:
    """Собирает ссылки на фотографии альбома через VK API."""
    url = f"https://{api_host}/method/photos.get"
    all_items = []
    seen_ids = set()
    offset = 0
    batch_size = 1000
    checked_huge_album = False

    while True:
        need = batch_size
        if max_photos:
            remaining = max_photos - len(all_items)
            if remaining <= 0:
                break
            need = min(batch_size, remaining)

        data = {
            "owner_id": owner_id,
            "album_id": album_id,
            "rev": rev,
            "count": need,
            "offset": offset,
            "access_token": token,
            "v": "5.199",
        }
        resp = requests.post(url, data=data, timeout=15).json()

        if "error" in resp:
            raise RuntimeError(f"Ошибка VK API: {resp['error']['error_msg']}")

        items = resp["response"]["items"]
        total_count = resp["response"]["count"]

        # Предупреждаем, если пользователь выбрал «скачать все», а в альбоме больше 1000 фото
        if not checked_huge_album and max_photos is None and total_count > 1000:
            checked_huge_album = True
            answer = input(
                f"\nВ альбоме {total_count} фото. Введи лимит (число) или нажми Enter, чтобы скачать все: "
            ).strip()
            if answer.isdigit() and int(answer) > 0:
                max_photos = int(answer)

        for item in items:
            pid = str(item["id"])
            if pid not in seen_ids:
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


def download_photos(items: list[dict], save_dir: str):
    """Скачивает фото в несколько потоков с защитой от повторов по photo_id и автоповтором."""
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
    photos = get_album_photos(
        owner_id=settings["owner_id"],
        album_id=settings["album_id"],
        rev=settings["rev"],
        max_photos=settings["max_photos"],
        token=token,
        api_host=api_host,
    )
    print(f"Запускаю загрузку {len(photos)} фото в {WORKERS} потоков в папку '{settings['save_dir']}'...")
    download_photos(photos, settings["save_dir"])
    print(f"Готово за {time.time() - start:.1f} сек.")


if __name__ == "__main__":
    main()
