# -*- mode: python ; coding: utf-8 -*-
# Сборка: py -m PyInstaller --noconfirm WorkTimeTracker.spec
# Результат: папка dist/WorkTimeTracker/ (WorkTimeTracker.exe + _internal/).
# Сборка onedir, а не onefile, сознательно: один процесс вместо двух (у onefile
# висит родитель-загрузчик), нет распаковки ~40 МБ во %TEMP% при каждом старте,
# меньше ложных срабатываний антивирусов. Данные (база, конфиг, журнал)
# программа создаёт рядом с .exe.

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[],
    # модули импортируются внутри функций (GUI/headless/demo грузятся по ключам)
    hiddenimports=['app_gui', 'headless', 'demo_data', 'ui_main', 'ui_dialogs', 'ui_timeline',
                   'ui_settings', 'ui_reports', 'report_export', 'schedule'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'unittest', 'pydoc', 'tests'],
    noarchive=False,
    optimize=0,
)

# --- выкидываем из Qt то, что виджетному приложению не нужно (~45 МБ) ---
DROP = (
    'opengl32sw.dll',            # программный OpenGL (20 МБ)
    'qt6pdf', 'qt6svg', 'qt6quick', 'qt6qml', 'qt6opengl', 'qt6virtualkeyboard',
    'libcrypto-3-x64', 'libssl-3-x64',   # OpenSSL для Qt не нужен: TLS делает Python
    '/plugins/tls/', '/plugins/networkinformation/', '/plugins/generic/',
    '/plugins/iconengines/',
)
KEEP_IMG = ('qico',)


def _keep(entry):
    name = entry[0].replace('\\', '/').lower()
    if any(d in name for d in DROP):
        return False
    if '/plugins/imageformats/' in name and not any(k in name for k in KEEP_IMG):
        return False
    if '/translations/' in name and not name.endswith('qtbase_ru.qm'):
        return False
    return True


a.binaries = [b for b in a.binaries if _keep(b)]
a.datas = [d for d in a.datas if _keep(d)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='WorkTimeTracker',
    icon='assets/app.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,          # UPX провоцирует ложные срабатывания антивирусов
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='WorkTimeTracker',
)
