<#
.SYNOPSIS
Reproducible Phase 4 Jury Demonstration:
  Scenario 1: Commit succeeds -> AFTER_COMMIT_BEFORE_READBACK fault -> API returns 503 UNKNOWN_TRANSACTION_OUTCOME ->
              RecoveryWorker reconciles against PostgreSQL -> exact same booking_reference returned on retry -> 0 duplicates.
  Scenario 2: Unresolved operation with permanent recovery failure -> safely escalated to responsible staff owner (HandoffTask).
#>

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
$ServerScript = Join-Path $RepoRoot "scripts\demo_isolated_server.py"
$WorkerScript = Join-Path $RepoRoot "scripts\run_isolated_worker_once.py"
$BaseUrl = "http://127.0.0.1:8011"
$BootstrapKey = if ($env:DEMO_AUTH_BOOTSTRAP_KEY) { $env:DEMO_AUTH_BOOTSTRAP_KEY } else { "careloop-synth-demo-bootstrap-dev-only" }
$SchemaName = "careloop_demo_p4_" + ([guid]::NewGuid().ToString("N").Substring(0, 10))

Write-Host "Starting isolated Phase 4 Jury Demo server (schema=$SchemaName)..."
$ServerOut = Join-Path $env:TEMP "careloop_demo_p4_out.log"
$ServerErr = Join-Path $env:TEMP "careloop_demo_p4_err.log"
if (Test-Path $ServerOut) { Remove-Item $ServerOut -Force }
if (Test-Path $ServerErr) { Remove-Item $ServerErr -Force }

$ServerProc = Start-Process -FilePath $PythonExe -ArgumentList "`"$ServerScript`" --host 127.0.0.1 --port 8011 --schema $SchemaName" -RedirectStandardOutput $ServerOut -RedirectStandardError $ServerErr -PassThru -NoNewWindow

try {
    $Ready = $false
    for ($i = 0; $i -lt 90; $i++) {
        if ($ServerProc.HasExited) {
            $errText = if (Test-Path $ServerErr) { Get-Content $ServerErr -Raw } else { "" }
            throw "Demo server exited early: $errText"
        }
        try {
            $health = Invoke-RestMethod -Uri "$BaseUrl/health" -Method Get -TimeoutSec 2
            if ($health.status -eq "ok") { $Ready = $true; break }
        } catch {
            Start-Sleep -Seconds 1
        }
    }
    if (-not $Ready) { throw "Timed out waiting for Phase 4 demo server." }

    # Authenticate synthetic receptionist
    $hospital = (Invoke-RestMethod -Uri "$BaseUrl/api/v1/hospitals?code=NAVACARE-BLR-SYNTH" -Method Get).items[0]
    $tokenResp = Invoke-RestMethod -Uri "$BaseUrl/api/v1/auth/demo-token" -Method Post -Headers @{ "X-Demo-Bootstrap-Key" = $BootstrapKey } -ContentType "application/json" -Body (@{
        hospital_code = "NAVACARE-BLR-SYNTH"
        actor_type = "STAFF"
        staff_code = "STF-SYN-001"
    } | ConvertTo-Json)
    $AuthHeaders = @{ "Authorization" = "Bearer $($tokenResp.access_token)" }

    $depts = (Invoke-RestMethod -Uri "$BaseUrl/api/v1/departments?hospital_id=$($hospital.id)&code=CARDIO" -Method Get).items
    $docs = (Invoke-RestMethod -Uri "$BaseUrl/api/v1/doctors?hospital_id=$($hospital.id)&department_id=$($depts[0].id)" -Method Get).items
    $slots = (Invoke-RestMethod -Uri "$BaseUrl/api/v1/slots?hospital_id=$($hospital.id)&doctor_id=$($docs[0].id)" -Method Get).items

    Write-Host "`n=== JURY SCENARIO 1: Post-Commit Readback Failure -> Evidence-Based Reconciliation ==="
    $rand1 = Get-Random -Minimum 100000 -Maximum 999999
    $p1 = (Invoke-RestMethod -Uri "$BaseUrl/api/v1/patients" -Method Post -Headers $AuthHeaders -ContentType "application/json" -Body (@{
        hospital_id = $hospital.id
        full_name = "Jury Demo One (Synthetic)"
        phone = "+919811$rand1"
    } | ConvertTo-Json)).patient
    $slot1 = $slots[0]
    $idemKey1 = "jury-recover-$rand1"
    $bookBody1 = @{
        hospital_id = $hospital.id
        patient_id = $p1.id
        department_id = $depts[0].id
        doctor_id = $docs[0].id
        slot_id = $slot1.id
        reason_for_visit = "Jury Scenario 1 - Unknown Commit Reconciliation"
    } | ConvertTo-Json

    $errStatus = 0
    $errCode = ""
    $actionId1 = ""
    $taskId1 = ""
    try {
        Invoke-WebRequest -Uri "$BaseUrl/api/v1/appointments" -Method Post -Headers ($AuthHeaders + @{
            "Idempotency-Key" = $idemKey1
            "X-CareLoop-Fault" = "AFTER_COMMIT_BEFORE_READBACK"
        }) -ContentType "application/json" -Body $bookBody1 -UseBasicParsing | Out-Null
    } catch {
        $errStatus = [int]$_.Exception.Response.StatusCode.value__
        $rawBody = if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            $_.ErrorDetails.Message
        } else {
            $stream = $_.Exception.Response.GetResponseStream()
            if ($stream.CanSeek) { $stream.Position = 0 }
            (New-Object System.IO.StreamReader($stream)).ReadToEnd()
        }
        $errJson = $rawBody | ConvertFrom-Json
        $errCode = $errJson.error.code
        $actionId1 = $errJson.error.details.action_intent_id
        $taskId1 = $errJson.error.details.recovery_task_id
    }
    Write-Host ("   1-4. API Response on Injected Readback Failure: HTTP {0} ({1}) | ActionId={2} | TaskId={3}" -f $errStatus, $errCode, $actionId1, $taskId1)
    if ($errStatus -ne 503 -or $errCode -ne "UNKNOWN_TRANSACTION_OUTCOME") {
        throw "Expected 503 UNKNOWN_TRANSACTION_OUTCOME"
    }

    $tasksList = Invoke-RestMethod -Uri "$BaseUrl/api/v1/recovery/tasks?resolution_status=PENDING" -Method Get -Headers $AuthHeaders
    Write-Host ("   5. Recovery Ledger unresolved PENDING count: {0}" -f $tasksList.total)

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $workerOutJson = & $PythonExe $WorkerScript --schema $SchemaName --action worker-once
    $sw.Stop()
    $recoveryMs = [math]::Round($sw.Elapsed.TotalMilliseconds, 1)
    Write-Host ("   6. RecoveryWorker finished in {0} ms: {1}" -f $recoveryMs, ($workerOutJson | Out-String).Trim())

    $actionStatus = Invoke-RestMethod -Uri "$BaseUrl/api/v1/actions/$actionId1" -Method Get -Headers $AuthHeaders
    Write-Host ("   7. Action Status after recovery: execution_status={0} logical_state={1} result_entity_id={2}" -f $actionStatus.execution_status, $actionStatus.logical_state, $actionStatus.result_entity_id)

    $replayResp = Invoke-RestMethod -Uri "$BaseUrl/api/v1/appointments" -Method Post -Headers ($AuthHeaders + @{ "Idempotency-Key" = $idemKey1 }) -ContentType "application/json" -Body $bookBody1
    Write-Host ("   8. Idempotent Retry Result: idempotent_replay={0} booking_ref={1} status={2}" -f $replayResp.idempotent_replay, $replayResp.appointment.booking_reference, $replayResp.appointment.status)

    $dbCounts = (& $PythonExe $WorkerScript --schema $SchemaName --action count-appointments --slot-id $slot1.id) | ConvertFrom-Json
    Write-Host ("   9. PostgreSQL Appointment Count for Slot: total={0} confirmed={1} refs=({2})" -f $dbCounts.total_for_slot, $dbCounts.confirmed_for_slot, ($dbCounts.booking_references -join ","))
    if ($dbCounts.confirmed_for_slot -ne 1) { throw "Duplicate or missing confirmed appointment!" }

    Write-Host "`n=== JURY SCENARIO 2: Permanent Recovery Failure -> Accountable Staff Escalation ==="
    $rand2 = Get-Random -Minimum 100000 -Maximum 999999
    $p2 = (Invoke-RestMethod -Uri "$BaseUrl/api/v1/patients" -Method Post -Headers $AuthHeaders -ContentType "application/json" -Body (@{
        hospital_id = $hospital.id
        full_name = "Jury Demo Two (Synthetic)"
        phone = "+919822$rand2"
    } | ConvertTo-Json)).patient
    $slot2 = $slots[1]
    $idemKey2 = "jury-escalate-$rand2"
    $actionId2 = ""
    try {
        Invoke-WebRequest -Uri "$BaseUrl/api/v1/appointments" -Method Post -Headers ($AuthHeaders + @{
            "Idempotency-Key" = $idemKey2
            "X-CareLoop-Fault" = "BEFORE_COMMIT"
        }) -ContentType "application/json" -Body (@{
            hospital_id = $hospital.id
            patient_id = $p2.id
            department_id = $depts[0].id
            doctor_id = $docs[0].id
            slot_id = $slot2.id
        } | ConvertTo-Json) -UseBasicParsing | Out-Null
    } catch {
        $rawBody2 = if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            $_.ErrorDetails.Message
        } else {
            $stream2 = $_.Exception.Response.GetResponseStream()
            if ($stream2.CanSeek) { $stream2.Position = 0 }
            (New-Object System.IO.StreamReader($stream2)).ReadToEnd()
        }
        $errJson2 = $rawBody2 | ConvertFrom-Json
        $actionId2 = $errJson2.error.details.action_intent_id
    }

    $sw2 = [System.Diagnostics.Stopwatch]::StartNew()
    $escWorkerOut = & $PythonExe $WorkerScript --schema $SchemaName --action worker-permanent-fail
    $sw2.Stop()
    $escMs = [math]::Round($sw2.Elapsed.TotalMilliseconds, 1)
    Write-Host ("   Escalation worker finished in {0} ms: {1}" -f $escMs, ($escWorkerOut | Out-String).Trim())

    $escAction = Invoke-RestMethod -Uri "$BaseUrl/api/v1/actions/$actionId2" -Method Get -Headers $AuthHeaders
    $handoff = $escAction.handoff_task
    Write-Host ("   Escalated Action: execution_status={0} logical_state={1}" -f $escAction.execution_status, $escAction.logical_state)
    Write-Host ("   Handoff Task: id={0} status={1} owner={2} queue={3} ack_at={4}" -f $handoff.id, $handoff.resolution_status, $handoff.assigned_staff_id, $handoff.queue_name, $handoff.acknowledged_at)
    if ($escAction.logical_state -ne "ESCALATED" -or -not $handoff.id) { throw "Escalation failed!" }

    Write-Host "`nPhase 4 Jury Demonstrations completed successfully."
}
finally {
    if ($ServerProc -and -not $ServerProc.HasExited) {
        Stop-Process -Id $ServerProc.Id -Force -ErrorAction SilentlyContinue
        Wait-Process -Id $ServerProc.Id -Timeout 10 -ErrorAction SilentlyContinue
    }
}
