import configparser
from pathlib import Path


DB_CONFIG_PATH = Path("/home/baris-brew/baris_brew_release/config/baris_brew.cnf")


def load_db_config(path=DB_CONFIG_PATH):
    # Passwords may contain %, # or ;, so do not interpolate or strip inline comments.
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with Path(path).open(encoding="utf-8-sig") as stream:
            parser.read_file(stream)
    except (OSError, UnicodeError, configparser.Error):
        raise RuntimeError(f"DB 설정 파일을 읽을 수 없습니다: {path}") from None

    if not parser.has_section("client"):
        raise RuntimeError(f"DB 설정 파일에 [client]가 없습니다: {path}")
    client = parser["client"]
    missing = [key for key in ("host", "user", "password", "database") if key not in client]
    if missing:
        raise RuntimeError("DB 설정 필수 항목 누락: " + ", ".join(missing))

    def value(key, default=None):
        result = client.get(key, default)
        if len(result) >= 2 and result[0] in ("'", '"') and result[-1] == result[0]:
            return result[1:-1]
        return result

    config = {key: value(key) for key in ("host", "user", "password", "database")}
    if any(not config[key].strip() for key in ("host", "user", "database")):
        raise RuntimeError("DB 설정의 host, user, database는 비어 있을 수 없습니다.")
    try:
        config["port"] = int(value("port", "3306"))
        if not 1 <= config["port"] <= 65535:
            raise ValueError()
    except ValueError:
        raise RuntimeError("DB 설정 port는 1~65535 사이의 정수여야 합니다.") from None
    config["charset"] = value("default-character-set", "utf8mb4")
    if not config["charset"]:
        raise RuntimeError("DB 설정 default-character-set은 비어 있을 수 없습니다.")
    return config


class DB_CONFIG:
    # Load once on application startup; never fall back to hard-coded credentials.
    config = load_db_config()
    ROBOT_INFO_TABLE = "T_ROBOT_INFO"
    COMPONENT_INFO_TABLE = "T_COMPONENT_INFO"
    ROBOT_SERVICE_REQ_TABLE = "T_ROBOT_SERVICE_REQ"
