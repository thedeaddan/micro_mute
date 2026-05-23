import ctypes
import ctypes.wintypes
import math
import os
import signal
import struct
import threading
import time
import wave
from ctypes import POINTER, cast
from dataclasses import dataclass
from pathlib import Path

import comtypes
from comtypes import CLSCTX_ALL
from PIL import Image, ImageDraw
import pystray
from pystray import MenuItem as item
import winsound

from pycaw.constants import CLSID_MMDeviceEnumerator
from pycaw.pycaw import EDataFlow, ERole, IAudioEndpointVolume, IMMDeviceEnumerator

APP_NAME = "MicTrayStatus"
POLL_INTERVAL = 0.35
ASSETS_DIR = Path(__file__).resolve().parent / "mic_tray_assets"
SOUND_ON_WAV = ASSETS_DIR / "on.wav"
SOUND_OFF_WAV = ASSETS_DIR / "off.wav"
SOUND_ON_MP3 = ASSETS_DIR / "on.mp3"
SOUND_OFF_MP3 = ASSETS_DIR / "off.mp3"
FALLBACK_SOUND_ON = ASSETS_DIR / "mic_on.wav"
FALLBACK_SOUND_OFF = ASSETS_DIR / "mic_off.wav"
ASSET_VERSION = "2"
ASSET_STAMP = ASSETS_DIR / ".asset_version"
HANDLED_CONSOLE_EVENTS = {0, 1, 2, 5, 6}
STATUS_SOUND_ALIAS = "MicTrayStatusSound"
WM_CLOSE = 0x0010
WM_QUERYENDSESSION = 0x0011
WM_ENDSESSION = 0x0016
WM_DESTROY = 0x0002


@dataclass
class MicState:
    status: str  # "live" | "muted" | "unavailable"
    title: str


class MicrophoneTrayApp:
    def __init__(self):
        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        self.started = False
        self.last_sound_status = None
        self.console_ctrl_handler = None
        self.signal_handlers_installed = False
        self.shutdown_hwnd = None
        self.shutdown_wndproc = None
        self.shutdown_window_class = f"{APP_NAME}ShutdownWindow"
        self.force_exit_started = False

        self.current_state = MicState(
            status="unavailable",
            title="Микрофон: недоступен",
        )

        self.icons = {
            "live": self._build_icon(kind="live"),
            "muted": self._build_icon(kind="muted"),
            "unavailable": self._build_icon(kind="unavailable"),
        }

        self.icon = pystray.Icon(
            APP_NAME,
            icon=self.icons["unavailable"],
            title="Микрофон: запуск...",
            menu=pystray.Menu(
                item(lambda _item: self._toggle_menu_text(), self.toggle_mute),
                item("Обновить", self.refresh_state),
                item("Выход", self.quit_app),
            ),
        )

    # -----------------------------
    # Инициализация / WAV
    # -----------------------------
    def ensure_assets(self):
        ASSETS_DIR.mkdir(parents=True, exist_ok=True)

        if (SOUND_ON_WAV.exists() and SOUND_OFF_WAV.exists()) or (
            SOUND_ON_MP3.exists() and SOUND_OFF_MP3.exists()
        ):
            return

        try:
            current_version = ASSET_STAMP.read_text(encoding="utf-8").strip()
        except OSError:
            current_version = ""

        needs_refresh = (
            current_version != ASSET_VERSION
            or not FALLBACK_SOUND_ON.exists()
            or not FALLBACK_SOUND_OFF.exists()
        )
        if not needs_refresh:
            return

        self._generate_wav(
            FALLBACK_SOUND_ON,
            tones=[
                (0.000, 540, 610, 0.85, 0.016, 0.170),
                (0.082, 760, 860, 0.95, 0.014, 0.180),
                (0.168, 980, 1030, 0.32, 0.010, 0.080),
            ],
            duration_ms=280,
            gain=0.15,
            brightness=0.15,
        )

        self._generate_wav(
            FALLBACK_SOUND_OFF,
            tones=[
                (0.000, 700, 620, 0.82, 0.020, 0.170),
                (0.092, 500, 390, 0.98, 0.018, 0.220),
            ],
            duration_ms=300,
            gain=0.17,
            brightness=0.07,
        )

        try:
            ASSET_STAMP.write_text(ASSET_VERSION, encoding="utf-8")
        except OSError:
            pass

    def _generate_wav(
        self,
        path: Path,
        tones,
        duration_ms=180,
        gain=0.16,
        sample_rate=44100,
        brightness=0.12,
    ):
        """
        Генерирует короткий мягкий UI-звук.
        tones = [
            (start_sec, freq_start_hz, freq_end_hz, amplitude, attack_sec, decay_sec),
            ...
        ]
        """
        total_samples = int(sample_rate * duration_ms / 1000.0)
        duration_sec = duration_ms / 1000.0
        tail_fade_sec = min(0.03, duration_sec / 4.0)
        soft_clip_normalizer = math.tanh(1.4)

        frames = bytearray()

        for i in range(total_samples):
            t = i / sample_rate

            sample = 0.0
            for start_t, freq_start, freq_end, amp, attack_sec, decay_sec in tones:
                local_t = t - start_t
                if local_t < 0.0 or local_t > decay_sec:
                    continue

                attack = min(1.0, local_t / max(attack_sec, 0.001))
                progress = min(1.0, local_t / max(decay_sec, 0.001))
                release = math.cos(progress * math.pi / 2.0) ** 2
                env = attack * release

                glide = freq_start * local_t
                if freq_end != freq_start:
                    glide += ((freq_end - freq_start) / max(decay_sec, 0.001)) * (local_t ** 2) / 2.0

                phase = 2.0 * math.pi * glide
                tone = math.sin(phase)
                tone += brightness * math.sin((phase * 2.0) + 0.18)
                tone += brightness * 0.30 * math.sin((phase * 3.0) + 0.05)
                sample += amp * env * tone

            if tail_fade_sec and t > duration_sec - tail_fade_sec:
                tail_progress = (t - (duration_sec - tail_fade_sec)) / tail_fade_sec
                sample *= math.cos(tail_progress * math.pi / 2.0) ** 2

            sample = math.tanh(sample * gain * 1.4) / soft_clip_normalizer
            sample = max(-1.0, min(1.0, sample))

            value = int(sample * 32767.0)
            frames += struct.pack("<h", value)

        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(frames)

    def _resolve_status_sound(self, status: str):
        if status == "live":
            if SOUND_ON_WAV.exists():
                return SOUND_ON_WAV
            if SOUND_ON_MP3.exists():
                return SOUND_ON_MP3
            if FALLBACK_SOUND_ON.exists():
                return FALLBACK_SOUND_ON
        elif status == "muted":
            if SOUND_OFF_WAV.exists():
                return SOUND_OFF_WAV
            if SOUND_OFF_MP3.exists():
                return SOUND_OFF_MP3
            if FALLBACK_SOUND_OFF.exists():
                return FALLBACK_SOUND_OFF
        return None

    def _mci_send(self, command: str) -> int:
        return ctypes.windll.winmm.mciSendStringW(command, None, 0, None)

    def _stop_status_sound(self):
        try:
            winsound.PlaySound(None, 0)
        except Exception:
            pass

        try:
            self._mci_send(f"stop {STATUS_SOUND_ALIAS}")
        except Exception:
            pass

        try:
            self._mci_send(f"close {STATUS_SOUND_ALIAS}")
        except Exception:
            pass

    def _play_media_file(self, path: Path) -> bool:
        suffix = path.suffix.lower()

        if suffix == ".mp3":
            self._stop_status_sound()
            path_text = str(path)

            try:
                open_result = self._mci_send(
                    f'open "{path_text}" type mpegvideo alias {STATUS_SOUND_ALIAS}'
                )
                if open_result != 0:
                    open_result = self._mci_send(
                        f'open "{path_text}" alias {STATUS_SOUND_ALIAS}'
                    )
                if open_result != 0:
                    return False

                return self._mci_send(f"play {STATUS_SOUND_ALIAS} from 0") == 0
            except Exception:
                return False

        if suffix == ".wav":
            try:
                winsound.PlaySound(
                    str(path),
                    winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
                )
                return True
            except Exception:
                return False

        return False

    # -----------------------------
    # Иконки
    # -----------------------------
    def _build_icon(self, kind: str) -> Image.Image:
        size = 64
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)

        if kind == "live":
            bg = (46, 204, 113, 255)
            label = "ON"
        elif kind == "muted":
            bg = (231, 76, 60, 255)
            label = "OFF"
        else:
            bg = (127, 140, 141, 255)
            label = "--"

        draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=bg)

        # Корпус микрофона
        draw.rounded_rectangle((22, 10, 42, 31), radius=9, fill="white")
        # Ножка
        draw.rectangle((30, 31, 34, 45), fill="white")
        # Подставка
        draw.rounded_rectangle((22, 45, 42, 51), radius=3, fill="white")

        if kind == "muted":
            draw.line((16, 16, 48, 48), fill=(255, 255, 255, 255), width=5)

        if kind == "unavailable":
            draw.line((17, 17, 47, 17), fill=(255, 255, 255, 220), width=4)
            draw.line((17, 47, 47, 47), fill=(255, 255, 255, 220), width=4)

        draw.rounded_rectangle((8, 50, 56, 60), radius=4, fill=(0, 0, 0, 110))
        draw.text((15, 49), label, fill="white")

        return image

    # -----------------------------
    # Audio endpoint
    # -----------------------------
    def _get_default_capture_endpoint(self):
        comtypes.CoInitialize()
        try:
            enumerator = comtypes.CoCreateInstance(
                CLSID_MMDeviceEnumerator,
                IMMDeviceEnumerator,
                comtypes.CLSCTX_INPROC_SERVER,
            )
            device = enumerator.GetDefaultAudioEndpoint(
                EDataFlow.eCapture.value,
                ERole.eMultimedia.value,
            )
            return device
        finally:
            # ВАЖНО: устройство возвращаем, но CoUninitialize здесь не делаем,
            # иначе COM-объект может отвалиться раньше времени.
            pass

    def _get_endpoint_volume(self):
        """
        Возвращает (volume, cleanup_func).
        cleanup_func нужно обязательно вызвать.
        """
        comtypes.CoInitialize()
        try:
            device = self._get_default_capture_endpoint()
            interface = device.Activate(
                IAudioEndpointVolume._iid_,
                CLSCTX_ALL,
                None,
            )
            volume = cast(interface, POINTER(IAudioEndpointVolume))

            def cleanup():
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass

            return volume, cleanup
        except Exception:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass
            raise

    def _read_mic_state(self) -> MicState:
        try:
            volume, cleanup = self._get_endpoint_volume()
            try:
                is_muted = bool(volume.GetMute())
                if is_muted:
                    return MicState(
                        status="muted",
                        title="Микрофон: MUTE",
                    )
                return MicState(
                    status="live",
                    title="Микрофон: ВКЛ",
                )
            finally:
                cleanup()
        except Exception:
            return MicState(
                status="unavailable",
                title="Микрофон: недоступен",
            )

    def _set_mute(self, mute: bool) -> bool:
        try:
            volume, cleanup = self._get_endpoint_volume()
            try:
                volume.SetMute(bool(mute), None)
                return True
            finally:
                cleanup()
        except Exception:
            return False

    # -----------------------------
    # Звук
    # -----------------------------
    def _play_status_sound(self, status: str):
        try:
            if status == self.last_sound_status:
                return

            if status == "unavailable":
                self._stop_status_sound()
            else:
                sound_path = self._resolve_status_sound(status)
                if sound_path is not None:
                    self._play_media_file(sound_path)

            self.last_sound_status = status
        except Exception:
            pass

    # -----------------------------
    # Трей / UI
    # -----------------------------
    def _toggle_menu_text(self) -> str:
        if self.current_state.status == "muted":
            return "Снять mute"
        if self.current_state.status == "live":
            return "Замьютить"
        return "Микрофон недоступен"

    def _apply_state(self, state: MicState, play_sound: bool):
        with self.lock:
            changed = state.status != self.current_state.status
            self.current_state = state

            self.icon.icon = self.icons[state.status]
            self.icon.title = state.title
            self.icon.visible = True
            self.icon.update_menu()

            if play_sound and changed and self.started:
                self._play_status_sound(state.status)

    def refresh_state(self, icon=None, menu_item=None):
        state = self._read_mic_state()
        self._apply_state(state, play_sound=False)

    def toggle_mute(self, icon=None, menu_item=None):
        state_before = self._read_mic_state()
        self._apply_state(state_before, play_sound=False)

        if state_before.status == "unavailable":
            return

        target_mute = state_before.status != "muted"
        ok = self._set_mute(target_mute)

        time.sleep(0.08)

        state_after = self._read_mic_state()
        self._apply_state(state_after, play_sound=ok)

    def notify(self, text: str):
        try:
            self.icon.notify(text, APP_NAME)
        except Exception:
            pass

    # -----------------------------
    # Мониторинг
    # -----------------------------
    def monitor_loop(self):
        first_pass = True

        while not self.stop_event.is_set():
            state = self._read_mic_state()
            self._apply_state(state, play_sound=not first_pass)
            first_pass = False
            self.stop_event.wait(POLL_INTERVAL)

    # -----------------------------
    # Остановка
    # -----------------------------
    def _force_process_exit_soon(self, delay_seconds=1.0):
        if self.force_exit_started:
            return

        self.force_exit_started = True

        def _exit_later():
            time.sleep(delay_seconds)
            os._exit(0)

        threading.Thread(target=_exit_later, daemon=True).start()

    def request_stop(self, force_process_exit=False):
        if self.stop_event.is_set():
            if force_process_exit:
                self._force_process_exit_soon()
            return

        self.stop_event.set()
        self._stop_status_sound()

        if force_process_exit:
            self._force_process_exit_soon()

        def _stop_icon():
            try:
                self.icon.stop()
            except Exception:
                pass

        threading.Thread(target=_stop_icon, daemon=True).start()

    def quit_app(self, icon=None, menu_item=None):
        self.request_stop()

    # -----------------------------
    # Сигналы / setup
    # -----------------------------
    def _install_signal_handlers(self):
        if self.signal_handlers_installed:
            return

        def _handler(signum, frame):
            self.request_stop()

        try:
            signal.signal(signal.SIGINT, _handler)
        except Exception:
            pass

        # Windows-specific: Ctrl+Break
        if hasattr(signal, "SIGBREAK"):
            try:
                signal.signal(signal.SIGBREAK, _handler)
            except Exception:
                pass

        try:
            signal.signal(signal.SIGTERM, _handler)
        except Exception:
            pass

        self.signal_handlers_installed = True

    def _install_console_ctrl_handler(self):
        if self.console_ctrl_handler is not None:
            return

        handler_type = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.DWORD)

        def _console_handler(ctrl_type):
            if ctrl_type in HANDLED_CONSOLE_EVENTS:
                force_exit = ctrl_type in {5, 6}
                threading.Thread(
                    target=self.request_stop,
                    kwargs={"force_process_exit": force_exit},
                    daemon=True,
                ).start()
                return True
            return False

        self.console_ctrl_handler = handler_type(_console_handler)

        try:
            ok = ctypes.windll.kernel32.SetConsoleCtrlHandler(self.console_ctrl_handler, True)
        except Exception:
            ok = False

        if not ok:
            self.console_ctrl_handler = None

    def _remove_console_ctrl_handler(self):
        if self.console_ctrl_handler is None:
            return

        try:
            ctypes.windll.kernel32.SetConsoleCtrlHandler(self.console_ctrl_handler, False)
        except Exception:
            pass

        self.console_ctrl_handler = None

    def _install_shutdown_message_window(self):
        if self.shutdown_hwnd:
            return

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        lresult_type = getattr(ctypes.wintypes, "LRESULT", ctypes.c_ssize_t)
        kernel32.GetModuleHandleW.argtypes = [ctypes.wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = ctypes.wintypes.HMODULE
        user32.CreateWindowExW.restype = ctypes.wintypes.HWND
        user32.CreateWindowExW.argtypes = [
            ctypes.wintypes.DWORD,
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.wintypes.HWND,
            ctypes.wintypes.HMENU,
            ctypes.wintypes.HINSTANCE,
            ctypes.wintypes.LPVOID,
        ]
        user32.DefWindowProcW.restype = lresult_type
        user32.DefWindowProcW.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            ctypes.wintypes.WPARAM,
            ctypes.wintypes.LPARAM,
        ]
        user32.DestroyWindow.argtypes = [ctypes.wintypes.HWND]
        user32.DestroyWindow.restype = ctypes.wintypes.BOOL

        wndproc_type = ctypes.WINFUNCTYPE(
            lresult_type,
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            ctypes.wintypes.WPARAM,
            ctypes.wintypes.LPARAM,
        )

        class WNDCLASS(ctypes.Structure):
            _fields_ = [
                ("style", ctypes.wintypes.UINT),
                ("lpfnWndProc", wndproc_type),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", ctypes.wintypes.HINSTANCE),
                ("hIcon", ctypes.wintypes.HICON),
                ("hCursor", ctypes.wintypes.HCURSOR),
                ("hbrBackground", ctypes.wintypes.HBRUSH),
                ("lpszMenuName", ctypes.wintypes.LPCWSTR),
                ("lpszClassName", ctypes.wintypes.LPCWSTR),
            ]

        def _wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_QUERYENDSESSION:
                self.request_stop(force_process_exit=True)
                return 1

            if msg == WM_ENDSESSION:
                if wparam:
                    self.request_stop(force_process_exit=True)
                return 0

            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0

            if msg == WM_DESTROY:
                return 0

            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self.shutdown_wndproc = wndproc_type(_wndproc)
        hinstance = kernel32.GetModuleHandleW(None)

        wc = WNDCLASS()
        wc.lpfnWndProc = self.shutdown_wndproc
        wc.hInstance = hinstance
        wc.lpszClassName = self.shutdown_window_class

        try:
            user32.RegisterClassW(ctypes.byref(wc))
        except Exception:
            pass

        hwnd = user32.CreateWindowExW(
            0,
            self.shutdown_window_class,
            f"{APP_NAME} shutdown handler",
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinstance,
            None,
        )

        if hwnd:
            self.shutdown_hwnd = hwnd

    def _remove_shutdown_message_window(self):
        if not self.shutdown_hwnd:
            return

        try:
            ctypes.windll.user32.DestroyWindow(self.shutdown_hwnd)
        except Exception:
            pass

        self.shutdown_hwnd = None

    def _setup(self, icon: pystray.Icon):
        if self.stop_event.is_set():
            icon.stop()
            return

        icon.visible = True
        initial = self._read_mic_state()
        self._apply_state(initial, play_sound=False)

        self.started = True

        t = threading.Thread(target=self.monitor_loop, daemon=True)
        t.start()

    def run(self):
        self.ensure_assets()
        self._install_signal_handlers()
        self._install_console_ctrl_handler()
        self._install_shutdown_message_window()

        try:
            self.icon.run(setup=self._setup)
        except KeyboardInterrupt:
            self.request_stop()
        finally:
            self.stop_event.set()
            self._remove_shutdown_message_window()
            self._remove_console_ctrl_handler()


def main():
    app = MicrophoneTrayApp()
    app.run()


if __name__ == "__main__":
    main()
    
