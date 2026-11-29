"""Системное хранилище секретов: macOS Keychain и Windows Credential Manager.

Используется через ctypes, без новых зависимостей. Значения — строки (JSON с токенами).
Если системное хранилище недоступно, core.secrets_store пишет в файл с правами 0600.
Отключить системное хранилище можно переменной RILS_NO_KEYCHAIN=1 (для диагностики).
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

SERVICE = "Rils"
ERR_SEC_ITEM_NOT_FOUND = -25300  # Security.framework: элемента нет
WIN_ERROR_NOT_FOUND = 1168
WIN_CRED_TYPE_GENERIC = 1
WIN_CRED_PERSIST_LOCAL_MACHINE = 2
WIN_CRED_BLOB_LIMIT = 2560  # байт, ограничение Credential Manager


class KeychainError(RuntimeError):
    pass


class SystemKeychain:
    """Интерфейс: get/set/delete по имени записи. get возвращает None, если записи нет."""

    title = "системное хранилище"

    def get(self, name: str) -> str | None:  # pragma: no cover - интерфейс
        raise NotImplementedError

    def set(self, name: str, text: str) -> None:  # pragma: no cover - интерфейс
        raise NotImplementedError

    def delete(self, name: str) -> None:  # pragma: no cover - интерфейс
        raise NotImplementedError


class MacKeychain(SystemKeychain):
    title = "связка ключей macOS (Keychain)"

    def __init__(self) -> None:
        self._lib = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        lib = self._lib
        lib.SecKeychainFindGenericPassword.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)]
        lib.SecKeychainFindGenericPassword.restype = ctypes.c_int32
        lib.SecKeychainAddGenericPassword.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p,
            ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
        lib.SecKeychainAddGenericPassword.restype = ctypes.c_int32
        lib.SecKeychainItemFreeContent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.SecKeychainItemFreeContent.restype = ctypes.c_int32

    def get(self, name: str) -> str | None:
        account = name.encode("utf-8")
        service = SERVICE.encode("utf-8")
        length = ctypes.c_uint32(0)
        data = ctypes.c_void_p()
        status = self._lib.SecKeychainFindGenericPassword(
            None, len(service), service, len(account), account, ctypes.byref(length), ctypes.byref(data), None)
        if status == ERR_SEC_ITEM_NOT_FOUND:
            return None
        if status != 0:
            raise KeychainError(f"Связка ключей macOS не отдала запись (код {status})")
        try:
            return ctypes.string_at(data, length.value).decode("utf-8")
        finally:
            self._lib.SecKeychainItemFreeContent(None, data)

    def set(self, name: str, text: str) -> None:
        self.delete(name)  # SecKeychainAddGenericPassword не перезаписывает существующую запись
        account = name.encode("utf-8")
        service = SERVICE.encode("utf-8")
        payload = text.encode("utf-8")
        status = self._lib.SecKeychainAddGenericPassword(
            None, len(service), service, len(account), account, len(payload), payload, None)
        if status != 0:
            raise KeychainError(f"Не удалось записать в связку ключей macOS (код {status})")

    def delete(self, name: str) -> None:
        # Удаление через штатную утилиту: секрет не попадает в аргументы процесса.
        import subprocess
        subprocess.run(["security", "delete-generic-password", "-s", SERVICE, "-a", name],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


class WindowsCredentialManager(SystemKeychain):
    title = "Диспетчер учётных данных Windows"

    def __init__(self) -> None:
        self._advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        adv = self._advapi
        adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
        adv.CredWriteW.restype = wintypes.BOOL
        adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
        adv.CredReadW.restype = wintypes.BOOL
        adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        adv.CredDeleteW.restype = wintypes.BOOL
        adv.CredFree.argtypes = [ctypes.c_void_p]
        adv.CredFree.restype = None

    @staticmethod
    def _target(name: str) -> str:
        return f"{SERVICE}:{name}"

    def get(self, name: str) -> str | None:
        pcred = ctypes.POINTER(_CREDENTIAL)()
        ok = self._advapi.CredReadW(self._target(name), WIN_CRED_TYPE_GENERIC, 0, ctypes.byref(pcred))
        if not ok:
            if ctypes.get_last_error() == WIN_ERROR_NOT_FOUND:
                return None
            raise KeychainError("Диспетчер учётных данных Windows не отдал запись")
        try:
            cred = pcred.contents
            blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize) if cred.CredentialBlobSize else b""
            return blob.decode("utf-8")
        finally:
            self._advapi.CredFree(pcred)

    def set(self, name: str, text: str) -> None:
        payload = text.encode("utf-8")
        if len(payload) > WIN_CRED_BLOB_LIMIT:
            raise KeychainError("Токены слишком большие для Диспетчера учётных данных")
        buffer = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        cred = _CREDENTIAL()
        cred.Type = WIN_CRED_TYPE_GENERIC
        cred.TargetName = self._target(name)
        cred.CredentialBlobSize = len(payload)
        cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = WIN_CRED_PERSIST_LOCAL_MACHINE
        if not self._advapi.CredWriteW(ctypes.byref(cred), 0):
            raise KeychainError("Не удалось записать в Диспетчер учётных данных Windows")

    def delete(self, name: str) -> None:
        self._advapi.CredDeleteW(self._target(name), WIN_CRED_TYPE_GENERIC, 0)


def default_keychain() -> SystemKeychain | None:
    """Системное хранилище этой платформы или None, если оно недоступно."""
    if os.environ.get("RILS_NO_KEYCHAIN") == "1":
        return None
    try:
        if sys.platform == "darwin":
            return MacKeychain()
        if sys.platform == "win32":
            return WindowsCredentialManager()
    except (OSError, AttributeError):
        return None
    return None  # Linux и прочие: используется резервный файл
