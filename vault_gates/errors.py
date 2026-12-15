"""Исключения инструмента."""


class VaultGatesError(Exception):
    """Базовая ошибка."""


class UsageError(VaultGatesError):
    """Ошибка аргументов запуска."""


class ToolMissingError(VaultGatesError):
    """Не найдена обязательная внешняя утилита."""


class ConversionError(VaultGatesError):
    """Ошибка конвертации файла."""


class RenameError(VaultGatesError):
    """Ошибка переименования."""


class Interrupted(VaultGatesError):
    """Прерывание по сигналу."""
