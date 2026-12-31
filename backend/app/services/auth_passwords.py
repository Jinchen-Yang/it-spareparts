"""主站 PBKDF2 口令与统一认证的失败时序填充。"""

import hashlib
import hmac
import os

_PBKDF2_ITERS = 200_000


# ---------- 口令散列（pbkdf2，stdlib，无额外依赖） ----------
def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, _PBKDF2_ITERS)
    return f"pbkdf2${_PBKDF2_ITERS}${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:  # noqa: BLE001
        return False


# 时序抹平：未知用户也跑一次等量 pbkdf2，避免"命中用户名慢/未命中快"暴露有效账号（用户名枚举旁路）
_DUMMY_PW_HASH = hash_password("__login_timing_equalizer__")
