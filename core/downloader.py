import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import requests
from config import SIZE_PRIO, WORKERS


def download(items: list[dict], out_dir: str, start_idx: int = 1):
    """Скачивает фото в несколько потоков с пропуском дубликатов по photo_id."""
    if not items:
        print("Фотографии для скачивания не найдены.")
        return

    os.makedirs(out_dir, exist_ok=True)

    done_ids = set()
    for fn in os.listdir(out_dir):
        m = re.search(r"photo_(\d+)\.jpg$", fn)
        if m:
            done_ids.add(m.group(1))

    if done_ids:
        print(f"В папке уже найдено {len(done_ids)} фото — дубликаты будут пропущены.")

    total = len(items)
    ok = 0
    skip = 0
    fail = 0
    lock = threading.Lock()
    hdrs = {"User-Agent": "Mozilla/5.0"}

    def worker(task):
        nonlocal ok, skip, fail
        i, ph = task
        pid = str(ph["id"])

        if pid in done_ids:
            with lock:
                skip += 1
            return

        best = max(
            ph["sizes"],
            key=lambda s: (s["width"] * s["height"], SIZE_PRIO.get(s.get("type", ""), 0)),
        )
        dst = os.path.join(out_dir, f"{i:05d}_photo_{pid}.jpg")

        for att in range(3):
            try:
                resp = requests.get(best["url"], headers=hdrs, timeout=20)
                resp.raise_for_status()
                with open(dst, "wb") as f:
                    f.write(resp.content)
                with lock:
                    ok += 1
                    done_ids.add(pid)
                    cnt = ok + skip + fail
                    if total <= 50 or cnt % 25 == 0 or cnt == total:
                        print(f"Прогресс: {cnt}/{total} (скачано: {ok}, пропущено: {skip}, ошибок: {fail})")
                return
            except Exception as err:
                if att < 2:
                    time.sleep(1.5 * (att + 1))
                else:
                    with lock:
                        fail += 1
                    print(f"[фото #{i}] Не удалось скачать после 3 попыток: {err}")

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        pool.map(worker, enumerate(items, start=start_idx))

    print(f"Итог: скачано {ok}, пропущено {skip}, ошибок {fail}.")
