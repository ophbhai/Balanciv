Set shell = CreateObject("WScript.Shell")
base = "C:\Users\hp\Downloads\Balanciv\balanciv"

cmdBackend = "cmd /c cd /d " & base & "\backend && set PYTHONPATH=" & base & "\backend && " & base & "\.venv\Scripts\python.exe -m uvicorn balanciv.api.app:app --host 127.0.0.1 --port 8000"
shell.Run cmdBackend, 0, False

cmdFrontend = "cmd /c cd /d " & base & "\frontend && .\node_modules\.bin\vite.cmd preview --host 127.0.0.1 --port 5173"
shell.Run cmdFrontend, 0, False

WScript.Sleep 2500
shell.Run "http://127.0.0.1:5173", 1, False
