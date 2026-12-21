import sys
import time
from api import get_album, get_album_count, get_feed, get_post, get_wall, resolve_owner
from auth import clear_session, get_tok
from cli import ask_cfg, ask_range
from config import WORKERS
from downloader import download


def main():
    if any(arg in ("--logout", "--clear-session") for arg in sys.argv[1:]):
        clear_session()
        return

    cfg = ask_cfg()
    tok, host = get_tok(cfg)

    mode = cfg["mode"]
    start_idx = 1

    if mode == "album":
        total = get_album_count(cfg["owner_id"], cfg["album_id"], tok, host)
        if not total:
            print("В альбоме нет фотографий.")
            return
        start, end = ask_range(total)
        start_idx = start
        t0 = time.time()
        photos = get_album(cfg["owner_id"], cfg["album_id"], cfg["rev"], start, end, tok, host)
    else:
        t0 = time.time()
        if mode == "wall":
            oid = cfg["owner_id"]
            if oid is None:
                oid = resolve_owner(cfg["name"], tok, host)
            photos = get_wall(oid, cfg["lim"], tok, host)
        elif mode == "post":
            photos = get_post(cfg["post_id"], tok, host)
        elif mode == "feed":
            photos = get_feed(cfg["lim"], tok, host)
        else:
            raise RuntimeError(f"Неизвестный режим: {mode}")

    print(f"Запускаю загрузку {len(photos)} фото в {WORKERS} потоков в папку '{cfg['dir']}'...")
    download(photos, cfg["dir"], start_idx)
    print(f"Готово за {time.time() - t0:.1f} сек.")


if __name__ == "__main__":
    main()
