' Jev DeepSeek launcher: one adapter, one app window
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = dir

' 1) adapter 已经在跑就不重复起
alive = False
On Error Resume Next
Set http = CreateObject("MSXML2.XMLHTTP")
http.Open "GET", "http://127.0.0.1:8765/health", False
http.Send
If Err.Number = 0 Then
  If http.Status = 200 Then alive = True
End If
Err.Clear
On Error GoTo 0
If Not alive Then
  sh.Run """" & dir & "\adapter.exe""", 0, False
  WScript.Sleep 1500
End If

' 2) 主程序已经在跑就不再开第二个窗口
running = False
On Error Resume Next
Set wmi = GetObject("winmgmts:\\.\root\cimv2")
Set procs = wmi.ExecQuery("SELECT ProcessId FROM Win32_Process WHERE Name='jev-chat-windows.exe'")
If procs.Count > 0 Then running = True
Err.Clear
On Error GoTo 0
If Not running Then
  sh.Run """" & dir & "\jev-chat-windows.exe""", 1, False
End If
