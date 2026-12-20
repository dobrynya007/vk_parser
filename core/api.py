import time
import requests
from config import API_VER


def vk_api(method: str, params: dict, tok: str, host: str):
    """Запрос к VK API с проверкой ошибок."""
    url = f"https://{host}/method/{method}"
    payload = {**params, "access_token": tok, "v": API_VER}
    resp = requests.post(url, data=payload, timeout=15).json()
    if "error" in resp:
        raise RuntimeError(f"Ошибка VK API ({method}): {resp['error']['error_msg']}")
    return resp["response"]


def resolve_owner(name: str, tok: str, host: str) -> int:
    """Короткое имя паблика или профиля -> числовой owner_id."""
    data = vk_api("utils.resolveScreenName", {"screen_name": name}, tok, host)
    if not data or not isinstance(data, dict) or "object_id" not in data:
        raise RuntimeError(f"Не удалось найти страницу или сообщество '{name}'.")
    oid = int(data["object_id"])
    return -oid if data.get("type") in ("group", "page", "event") else oid


def post_photos(post: dict) -> list[dict]:
    """Достаёт фото из поста и вложенных репостов."""
    res = []
    for att in post.get("attachments", []):
        if att.get("type") == "photo" and att.get("photo", {}).get("sizes"):
            res.append(att["photo"])
    for rep in post.get("copy_history", []):
        res.extend(post_photos(rep))
    return res


def get_album(
    owner_id: int,
    album_id: str,
    rev: int,
    lim: int | None,
    tok: str,
    host: str,
) -> list[dict]:
    """Собирает фото альбома через photos.get."""
    res = []
    seen = set()
    offset = 0
    batch = 1000
    asked = False

    while True:
        need = min(batch, lim - len(res)) if lim else batch
        if lim and need <= 0:
            break

        data = vk_api(
            "photos.get",
            {
                "owner_id": owner_id,
                "album_id": album_id,
                "rev": rev,
                "count": need,
                "offset": offset,
            },
            tok,
            host,
        )
        items = data["items"]
        total = data["count"]

        if not asked and lim is None and total > 1000:
            asked = True
            ans = input(
                f"\nВ альбоме {total} фото. Введи лимит (число) или нажми Enter, чтобы скачать все: "
            ).strip()
            if ans.isdigit() and int(ans) > 0:
                lim = int(ans)

        for item in items:
            pid = str(item["id"])
            if pid not in seen and item.get("sizes"):
                seen.add(pid)
                res.append(item)
                if lim and len(res) >= lim:
                    break

        print(f"Собрано ссылок: {len(res)} из {total}")
        offset += len(items)
        if offset >= total or not items or (lim and len(res) >= lim):
            break
        time.sleep(0.35)

    return res


def get_wall(
    owner_id: int,
    lim: int | None,
    tok: str,
    host: str,
) -> list[dict]:
    """Собирает фото со стены сообщества или профиля через wall.get."""
    res = []
    seen = set()
    offset = 0
    batch = 100
    asked = False

    while True:
        data = vk_api(
            "wall.get",
            {"owner_id": owner_id, "count": batch, "offset": offset},
            tok,
            host,
        )
        posts = data["items"]
        total = data["count"]

        if not asked and lim is None and total > 300:
            asked = True
            ans = input(
                f"\nНа стене {total} постов. Введи лимит фото (число) или нажми Enter, чтобы скачать все: "
            ).strip()
            if ans.isdigit() and int(ans) > 0:
                lim = int(ans)

        for post in posts:
            for ph in post_photos(post):
                pid = str(ph["id"])
                if pid not in seen:
                    seen.add(pid)
                    res.append(ph)
                    if lim and len(res) >= lim:
                        break
            if lim and len(res) >= lim:
                break

        offset += len(posts)
        print(f"Просмотрено постов: {min(offset, total)}/{total} | найдено фото: {len(res)}")
        if offset >= total or not posts or (lim and len(res) >= lim):
            break
        time.sleep(0.35)

    return res


def get_post(post_id: str, tok: str, host: str) -> list[dict]:
    """Собирает все фото одного поста через wall.getById."""
    data = vk_api("wall.getById", {"posts": post_id}, tok, host)
    posts = data["items"] if isinstance(data, dict) else data

    res = []
    seen = set()
    for post in posts:
        for ph in post_photos(post):
            pid = str(ph["id"])
            if pid not in seen:
                seen.add(pid)
                res.append(ph)

    print(f"Найдено фото в посте: {len(res)}")
    return res


def get_feed(lim: int, tok: str, host: str) -> list[dict]:
    """Собирает фото из личной ленты через newsfeed.get."""
    res = []
    seen = set()
    start_from = None
    scanned = 0

    while len(res) < lim:
        params = {"filters": "post", "count": 100}
        if start_from:
            params["start_from"] = start_from

        data = vk_api("newsfeed.get", params, tok, host)
        posts = data.get("items", [])
        if not posts:
            break

        scanned += len(posts)
        for post in posts:
            for ph in post_photos(post):
                pid = str(ph["id"])
                if pid not in seen:
                    seen.add(pid)
                    res.append(ph)
                    if len(res) >= lim:
                        break
            if len(res) >= lim:
                break

        print(f"Просмотрено постов в ленте: {scanned} | найдено фото: {len(res)}/{lim}")
        start_from = data.get("next_from")
        if not start_from:
            break
        time.sleep(0.35)

    return res
