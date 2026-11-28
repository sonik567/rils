"""Форматирование длительности и размера для интерфейса."""


def format_duration(seconds: float) -> str:
    """80.5 -> '01:20.5', 3725 -> '1:02:05.0'."""
    seconds = max(0.0, seconds)
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(int(minutes), 60)
    if hours:
        return f"{hours}:{minutes:02d}:{sec:04.1f}"
    return f"{minutes:02d}:{sec:04.1f}"


def format_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} Б"
    for unit in ("КБ", "МБ", "ГБ"):
        num_bytes /= 1024
        if num_bytes < 1024 or unit == "ГБ":
            return f"{num_bytes:.1f} {unit}" if num_bytes < 10 else f"{num_bytes:.0f} {unit}"
    return f"{num_bytes:.0f} ГБ"  # недостижимо, но нужно для статической проверки
