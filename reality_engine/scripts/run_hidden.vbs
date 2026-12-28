' Run a .cmd hidden (window style 0), wait for it, and return its exit code so
' Task Scheduler records failures instead of a fire-and-forget 0.
' cmd.exe opens the file: opened directly, a file with the low integrity label the Codex
' sandbox leaves on this folder brings up "Open File - Security Warning".
q = Chr(34)
rc = CreateObject("Wscript.Shell").Run("cmd.exe /d /s /c " & q & q & WScript.Arguments(0) & q & q, 0, True)
WScript.Quit rc
