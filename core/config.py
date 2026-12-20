WORKERS = 6  # оптимально, чтобы ВК не рвал соединение
API_VER = "5.199"
SESSION_FILE = ".vk_session.json"

SIZE_PRIO = {
    "s": 1, "m": 2, "o": 3, "p": 4, "q": 5,
    "r": 6, "x": 7, "y": 8, "z": 9, "w": 10,
}

SPECIAL_ALBUMS = {
    "0": "profile",  # фото профиля
    "00": "wall",    # фото со стены
    "000": "saved",  # сохранённые фото
}
