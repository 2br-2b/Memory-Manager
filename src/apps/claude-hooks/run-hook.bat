@echo off
echo %DATE% %TIME% hook fired >> "%USERPROFILE%\persistag-hooks.log"
set PERSISTAG_USER_ID=%USERNAME%
node "C:\Users\abold\Desktop\Memory Manager\src\apps\claude-hooks\dist\index.js"
