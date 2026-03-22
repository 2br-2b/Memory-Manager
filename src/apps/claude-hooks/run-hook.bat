@echo off
echo %DATE% %TIME% hook fired >> "%USERPROFILE%\persistag-hooks.log"
set PERSISTAG_USER_ID=john
set PERSISTAG_API_KEY=persistag-dev-key
node "C:\Users\abold\Desktop\Memory Manager\src\apps\claude-hooks\dist\index.js"
