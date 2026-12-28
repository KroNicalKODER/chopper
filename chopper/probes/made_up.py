"""Invented keys and passwords for the probes, made when they run: written in the code they set off secret scanners."""
import random
import string


def made_up(length: int, seed: str) -> str:
    """Letters and digits; the same for the same seed, also in another process."""
    r = random.Random(seed)
    text = [r.choice(kind) for kind in (string.ascii_uppercase, string.ascii_lowercase, string.digits)]
    text += r.choices(string.ascii_letters + string.digits, k=length - 3)
    r.shuffle(text)
    return "".join(text)
