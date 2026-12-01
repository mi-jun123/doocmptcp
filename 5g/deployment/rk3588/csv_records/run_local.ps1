param([ValidateSet('scan','ingest','organize','clear')][string]$Action='scan',
      [ValidateSet('auto','switch','aggregation')][string]$Kind='auto',
      [string]$RunId,[string]$Output)
$ErrorActionPreference='Stop'
$csvRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$csvArgs=@('-B',(Join-Path $PSScriptRoot 'export_csv.py'),$Action)
if($Action -in @('scan','ingest')){$csvArgs+=@('--kind',$Kind)}
if($Action -eq 'ingest'){
 if($RunId -notmatch '^[A-Za-z0-9_-]{1,60}$'){throw 'Supply the existing experiment RunId.'}
 $csvArgs+=@('--input',(Join-Path $csvRoot "experiments/new_runs/rk3588/$RunId"),'--run-id',$RunId)
} elseif($Action -eq 'scan') {$csvArgs+=@('--source-root',(Join-Path $csvRoot 'experiments/new_runs/rk3588'))}
if($Output){$csvArgs+=@('--output',$Output)}
$csvPriorEncoding=[Console]::OutputEncoding
$csvPriorPipeEncoding=$OutputEncoding
try {
 $csvUtf8=[System.Text.UTF8Encoding]::new($false)
 [Console]::OutputEncoding=$csvUtf8
 $OutputEncoding=$csvUtf8
 & python -X utf8 @csvArgs
 $csvExit=$LASTEXITCODE
} finally {
 [Console]::OutputEncoding=$csvPriorEncoding
 $OutputEncoding=$csvPriorPipeEncoding
}
exit $csvExit
