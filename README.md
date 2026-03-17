# MicTrayStatus

Небольшой Windows-трей-индикатор для микрофона.

Приложение показывает текущее состояние микрофона в системном трее, позволяет быстро переключать mute и проигрывает короткие звуки при смене состояния.

## Возможности

- Показывает состояние микрофона в трее: `ON`, `OFF`, `--`
- Переключает mute через меню трея
- Проигрывает пользовательские звуки `on.wav` и `off.wav`
- Корректно реагирует на `Ctrl+C` и завершение процесса
- Поддерживает сборку в `exe` через `PyInstaller`

## Требования

- Windows 10/11
- Python 3.14
- Доступ к стандартному Windows Core Audio API

## Структура проекта

- `main.py` — основная логика приложения
- `mic_tray_assets/on.wav` — звук при включении микрофона
- `mic_tray_assets/off.wav` — звук при выключении микрофона

Если `on.wav` и `off.wav` отсутствуют, приложение может сгенерировать fallback-звуки автоматически.

## Установка

```powershell
py -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

## Запуск

```powershell
.\venv\Scripts\python.exe .\main.py
```

## Сборка EXE

```powershell
.\venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name MicTrayStatus --add-data "mic_tray_assets;mic_tray_assets" --hidden-import pystray._win32 .\main.py
```

Готовый файл будет лежать в `dist\MicTrayStatus.exe`.

## Автозагрузка Windows

Чтобы приложение запускалось автоматически при входе в систему, положите `MicTrayStatus.exe` в папку:

```text
%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup
```

