# Конвертация .docx в .pdf через Microsoft Word (обновляет оглавление и поля).
# Запуск: powershell -ExecutionPolicy Bypass -File tools\docx2pdf.ps1 <файл.docx> [<файл.docx> ...]

param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Files)

$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
try {
    foreach ($file in $Files) {
        $full = (Resolve-Path $file).Path
        $doc = $word.Documents.Open($full, $false, $false)
        try {
            $doc.Fields.Update() | Out-Null
            for ($i = 1; $i -le $doc.TablesOfContents.Count; $i++) {
                $doc.TablesOfContents.Item($i).Update() | Out-Null
            }
            $pdf = [System.IO.Path]::ChangeExtension($full, '.pdf')
            $doc.SaveAs2($pdf, 17)
            $pages = $doc.ComputeStatistics(2)
            Write-Host "$([System.IO.Path]::GetFileName($full)): $pages стр. -> $pdf"
        }
        finally {
            $doc.Close(0)
        }
    }
}
finally {
    $word.Quit()
    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($word) | Out-Null
}
