import sys
import time
from api import get_album, get_feed, get_post, get_wall, resolve_owner
from auth import clear_session, get_tok
from cli import ask_cfg
from config import WORKERS
from downloader import download


def main():
    if any(arg in ("--logout", "--clear-session") for arg in sys.argv[1:]):
        clear_session()
        return

    cfg = ask_cfg()
    tok, host = get_tok(cfg)

    t0 = time.time()
    mode = cfg["mode"]

    if mode == "album":
        photos = get_album(cfg["owner_id"], cfg["album_id"], cfg["rev"], cfg["lim"], tok, host)
    elif mode == "wall":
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
    download(photos, cfg["dir"])
    print(f"Готово за {time.time() - t0:.1f} сек.")


if __name__ == "__main__":
    main()
