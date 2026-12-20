# Claqo - libera la porta del server prima dell'avvio (usato da Claqo.bat).
#
# In sviluppo uvicorn gira con --reload: un processo "reloader" possiede la
# porta e un worker figlio (multiprocessing spawn) serve le richieste.
# Chiudere solo il proprietario lascia vivo il worker, che tiene la porta e
# continua a servire il codice vecchio (gli "zombie" su :8000). Qui si chiude
# il proprietario E i suoi figli, finche' la porta non e' libera.
# Tocca solo processi legati alla porta indicata.
param([int]$Port = 8000)

for ($round = 0; $round -lt 5; $round++) {
    $owners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 })
    if ($owners.Count -eq 0) { exit 0 }
    foreach ($owner in $owners) {
        Get-CimInstance Win32_Process -Filter ("ParentProcessId=" + $owner) -ErrorAction SilentlyContinue |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Stop-Process -Id $owner -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 700
}

if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "  [attenzione] La porta $Port e' ancora occupata da un altro programma."
}
