@echo off
chcp 65001 >nul
title SYS//MONITOR - Capteurs Windows

echo.
echo  ╔══════════════════════════════════════════╗
echo  ║         SYS//MONITOR  v1.0               ║
echo  ║   Tableau de bord des capteurs Windows   ║
echo  ╚══════════════════════════════════════════╝
echo.

:: Vérifie si Python est installé
python --version >nul 2>&1
if errorlevel 1 (
    echo  [ERREUR] Python n'est pas installe !
    echo  Telecharge Python sur https://python.org
    pause
    exit /b 1
)

echo  [1/3] Installation des dependances Python...
pip install psutil wmi --quiet

echo  [2/3] Demarrage du serveur de capteurs...
start "" http://localhost:8765

echo  [3/3] Lancement...
echo.
echo  Le dashboard va s'ouvrir dans ton navigateur.
echo  Laisse cette fenetre ouverte !
echo.

python server.py

pause
