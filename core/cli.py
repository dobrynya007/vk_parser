import re
from urllib.parse import parse_qs, urlparse
from auth import clear_session, has_session
from config import SESSION_FILE, SPECIAL_ALBUMS


def parse_url(url: str) -> dict:
    """Определяет режим работы и параметры по ссылке ВК."""
    raw = url.strip()
    if not raw:
        raise ValueError("Ссылка не может быть пустой.")

    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "https://" + raw

    u = urlparse(raw)
    host = u.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]
    if host not in ("vk.com", "vk.ru"):
        raise ValueError("Нужна ссылка на vk.com или vk.ru.")

    path = u.path.strip("/")
    q = parse_qs(u.query)

    # 1. Отдельный пост (?w=wall-123_456 или /wall-123_456)
    w = q.get("w", [""])[0]
    m = re.search(r"wall(-?\d+_\d+)", w) or re.match(r"^wall(-?\d+_\d+)$", path)
    if m:
        post_id = m.group(1)
        return {
            "mode": "post",
            "post_id": post_id,
            "dir": f"vk_post_{post_id.replace('-', 'club_')}",
        }

    # 2. Альбом (/album-123_00 или ?z=album...)
    m = re.search(r"album(-?\d+)_(\d+)", raw)
    if m:
        oid = int(m.group(1))
        raw_aid = m.group(2)
        aid = SPECIAL_ALBUMS.get(raw_aid, raw_aid)
        rev = 1 if q.get("rev", ["0"])[0] == "1" else 0
        return {
            "mode": "album",
            "owner_id": oid,
            "album_id": aid,
            "rev": rev,
            "dir": f"vk_album_{abs(oid)}_{aid}",
        }

    # 3. Личная новостная лента (/feed)
    seg = path.split("/")[0] if path else ""
    if seg == "feed":
        return {"mode": "feed", "dir": "vk_feed"}

    # 4. Стена паблика или профиля
    if not seg:
        raise ValueError(
            "Не удалось распознать ссылку. Примеры: альбом, паблик/профиль, пост или vk.com/feed"
        )

    m = re.match(r"^wall(-?\d+)$", seg)
    if m:
        oid = int(m.group(1))
        return {"mode": "wall", "owner_id": oid, "name": None, "dir": f"vk_wall_{abs(oid)}"}

    m = re.match(r"^(?:club|public|event)(\d+)$", seg)
    if m:
        return {"mode": "wall", "owner_id": -int(m.group(1)), "name": None, "dir": f"vk_wall_{m.group(1)}"}

    m = re.match(r"^id(\d+)$", seg)
    if m:
        oid = int(m.group(1))
        return {"mode": "wall", "owner_id": oid, "name": None, "dir": f"vk_wall_id{oid}"}

    return {"mode": "wall", "owner_id": None, "name": seg, "dir": f"vk_wall_{seg}"}


def ask_cfg() -> dict:
    """Разово спрашивает параметры запуска в терминале."""
    print("=== Настройка запуска ===")
    print("Поддерживаются ссылки на: альбом, стену паблика/профиля, отдельный пост или vk.com/feed")
    if has_session():
        print(f"Активна сохранённая сессия ({SESSION_FILE}). Для очистки введи 'logout' или запусти с флагом --logout.")
    print()

    labels = {
        "album": "Альбом",
        "wall": "Стена сообщества/профиля",
        "post": "Отдельный пост",
        "feed": "Личная новостная лента",
    }

    while True:
        raw = input("1. Вставь ссылку ВК: ").strip()
        if raw.lower() == "logout":
            clear_session()
            print()
            continue
        try:
            cfg = parse_url(raw)
            break
        except ValueError as err:
            print(f"   Ошибка: {err}\n")

    mode = cfg["mode"]
    print(f"   Определён режим: {labels[mode]}")

    step = 2
    lim = None
    rev = cfg.get("rev", 1)

    if mode == "feed":
        while True:
            ans = input(f"{step}. Сколько фото скачать из ленты? [Enter = 100]: ").strip()
            if not ans:
                lim = 100
                break
            if ans.isdigit() and int(ans) > 0:
                lim = int(ans)
                break
            print("   Введи положительное число или нажми Enter.")
        step += 1
    elif mode == "wall":
        while True:
            ans = input(f"{step}. Сколько фото скачать? (число или Enter — все): ").strip()
            if not ans:
                lim = None
                break
            if ans.isdigit() and int(ans) > 0:
                lim = int(ans)
                break
            print("   Введи положительное число или просто нажми Enter.")
        step += 1

    if mode == "album":
        dfl = rev
        while True:
            ans = input(
                f"{step}. Порядок (1 — сначала новые, 0 — сначала старые) [Enter = {dfl}]: "
            ).strip()
            if not ans:
                rev = dfl
                break
            if ans in ("0", "1"):
                rev = int(ans)
                break
            print("   Введи 1, 0 или просто нажми Enter.")
        step += 1

    dfl_dir = cfg["dir"]
    cfg["dir"] = input(f"{step}. Папка для сохранения [Enter = {dfl_dir}]: ").strip() or dfl_dir
    cfg["lim"] = lim
    cfg["rev"] = rev
    return cfg


def ask_range(total: int) -> tuple[int, int]:
    """Спрашивает диапазон фото (с 1 по total включительно)."""
    print(f"\nВ альбоме всего {total} фото.")
    print("Формат: Enter — все | '500' — первые 500 | '40000-45000' — диапазон | '40000-' — до конца")

    while True:
        ans = input("Какие фото скачать?: ").strip()
        if not ans:
            return 1, total

        if ans.isdigit():
            n = int(ans)
            if 1 <= n <= total:
                return 1, n
            print(f"   Введи число от 1 до {total}.")
            continue

        m = re.fullmatch(r"(\d+)\s*[-:]\s*(\d*)", ans)
        if m:
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else total
            if start < 1 or start > total:
                print(f"   Начало должно быть от 1 до {total}.")
                continue
            if end < start:
                print("   Конец диапазона не может быть меньше начала.")
                continue
            if end > total:
                print(f"   Конец больше {total}, обрезаю до {total}.")
                end = total
            return start, end

        print("   Неверный формат. Пример: 40000-45000")
