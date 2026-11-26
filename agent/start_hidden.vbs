' Launch the CYD Pad agent with no console window.
'
' To run it at login: press Win+R, type  shell:startup  and press Enter,
' then put a shortcut to this file in the folder that opens.

Set sh  = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

here = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = here

' pyw.exe is the windowless Python launcher and is on PATH with a normal
' python.org install. Swap in the full path to pythonw.exe if it is not.
On Error Resume Next
sh.Run "pyw """ & here & "\agent.py"" --tray", 0, False
If Err.Number <> 0 Then
  MsgBox "Could not start the agent." & vbCrLf & _
         "pyw.exe was not found - install Python with the launcher, or edit " & _
         WScript.ScriptName & " to point at pythonw.exe.", 16, "CYD Pad"
End If
