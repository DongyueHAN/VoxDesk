param([ValidateSet('fish','neutral')]$Edition='fish')
$ErrorActionPreference='Stop'
$lab=Join-Path $env:LOCALAPPDATA 'VoxAlpha21'
$root=Join-Path $lab 'Fish'
$target=Join-Path $lab 'current-plugin\lib'
$exe=Join-Path $env:LOCALAPPDATA 'Programs\DeepSeek Harness\DeepSeek Harness.exe'
$junction=Get-Item (Join-Path $env:USERPROFILE '.dsh\profiles\desktop\node_modules\dsh-purple-companion-p1a')
if([IO.Path]::GetFullPath([string]$junction.Target) -ne (Join-Path $lab 'current-plugin')){throw 'DSH plugin location has changed.'}
$items='client.js','index.js','..\voice\model.mjs','..\voice\service.mjs','..\voice\work-intent.mjs','..\voice\journal.mjs','..\voice\kws-wenetspeech\keywords.txt','..\voice\duplex\worker.mjs'
foreach($name in $items){
  $hash=(Get-FileHash "$target\$name").Hash
  $base=Split-Path $name -Leaf
  if($hash -notin @((Get-FileHash "$root\neutral\$base").Hash,(Get-FileHash "$root\$base").Hash)){throw "New DSH plugin detected. Keep the new files and rebuild Fish Edition. $name"}
}
if(!(Test-Path $exe)){throw 'DSH not found'}
$main=Get-CimInstance Win32_Process -Filter "Name='DeepSeek Harness.exe'"|Where-Object {$_.ExecutablePath -eq $exe -and $_.CommandLine -notmatch '--type=|--expose-internals|VoxAlpha21' -and $_.ParentProcessId -notin @(Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue).Id}
if(@($main).Count -gt 1){throw 'Multiple DSH instances. Exit DSH before switching.'}
$fish=$Edition -eq 'fish'
if($main){
  if($fish -and (Test-Path "$root\enabled") -and (Get-Process electron -ErrorAction SilentlyContinue|Where-Object Path -eq "$root\runtime\electron.exe") -and ((Get-FileHash "$target\client.js").Hash -eq (Get-FileHash "$root\client.js").Hash)){return}
  Add-Type -AssemblyName PresentationFramework
  $msg="切换版本需要重新启动 DSH，未保存内容和语音会话将丢失。已保存工作并允许现在重启吗？"
  if([Windows.MessageBox]::Show($msg,'大肥鱼 · 桌面语音','YesNo','Warning','No') -ne 'Yes'){return}
  $p=Get-CimInstance Win32_Process -Filter "ProcessId=$($main.ProcessId)"
  if($p.ExecutablePath -ne $exe -or $p.CreationDate -ne $main.CreationDate){throw 'DSH instance changed'}
  & taskkill.exe /PID $p.ProcessId /T /F | Out-Null
  if($LASTEXITCODE){throw 'DSH is still running'}
  Start-Sleep -Seconds 2
}
if($fish){
  Copy-Item -LiteralPath "$root\bridge.mjs" -Destination "$target\bridge.mjs" -Force
  New-Item -ItemType File -Path "$root\enabled" -Force|Out-Null
  Set-Content "$root\host.state" 'starting'
  $from=$root
}else{
  $from="$root\neutral"
  if(Test-Path "$root\enabled"){Remove-Item -LiteralPath "$root\enabled"}
}
foreach($name in $items){
  $base=Split-Path $name -Leaf
  Copy-Item -LiteralPath "$from\$base" -Destination "$target\$name" -Force
  if((Get-FileHash "$from\$base").Hash -ne (Get-FileHash "$target\$name").Hash){throw 'Plugin copy failed'}
}
if(!$fish -and (Test-Path "$target\bridge.mjs") -and ((Get-FileHash "$target\bridge.mjs").Hash -eq (Get-FileHash "$root\bridge.mjs").Hash)){Remove-Item -LiteralPath "$target\bridge.mjs"}
$env:NODE_USE_SYSTEM_CA='1'
$env:DSH_HOME=Join-Path $env:USERPROFILE '.dsh'
$env:VOX_DUPLEX_HOME=Join-Path $lab 'worker'
Start-Process -FilePath $exe -WorkingDirectory (Split-Path $exe) -WindowStyle Normal -PassThru |Select-Object Id
