' One proof-desk poll cycle with no visible window (run by the scheduled task).
' Only the local, isolated peer verifier runs here. No model or cloud runner.
Set fso = CreateObject("Scripting.FileSystemObject")
repo = fso.GetParentFolderName(fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName)))
If Not fso.FolderExists(repo & "\state") Then fso.CreateFolder(repo & "\state")
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = repo
If Not fso.FileExists(repo & "\proof\peer.py") Then WScript.Quit 1
result = sh.Run("cmd /c "".venv\Scripts\python.exe -m proof.peer --once >> state\desk.log 2>&1""", 0, True)
WScript.Quit result
