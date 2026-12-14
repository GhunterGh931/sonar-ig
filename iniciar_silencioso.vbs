' Wrapper silencioso para iniciar o Sonar IG sem piscar janela de terminal
Dim fso, pasta, shell, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
pasta = fso.GetParentFolderName(WScript.ScriptFullName)
Set shell = CreateObject("WScript.Shell")
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & pasta & "\iniciar_silencioso.ps1"""
shell.Run cmd, 0, False
