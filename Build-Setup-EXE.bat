@echo off
cd /d "%~dp0"
py -3.12 -m venv .venv-setup || goto fail
.venv-setup\Scripts\python.exe -m pip install -r requirements-setup.txt || goto fail
.venv-setup\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name GT-Bot-Setup --collect-submodules dotenv --collect-data tzdata --add-data "assets/gt_bot-avatar.png;assets" setup_panel.py || goto fail
echo Built dist\GT-Bot-Setup.exe
pause
exit /b 0
:fail
echo Build failed. Install Python 3.12 for Windows and try again.
pause
exit /b 1
