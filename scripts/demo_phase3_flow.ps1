<#
.SYNOPSIS
Reproducible Phase 3 end-to-end API demonstration against an isolated temporary PostgreSQL schema.

.DESCRIPTION
Starts scripts/demo_isolated_server.py on http://127.0.0.1:8010, runs:
  1. Hospital, Department, Doctor, Slot discovery
  2. Synthetic demo staff authentication
  3. Patient registration + consent + multi-factor identification
  4. Atomic appointment booking + verified confirmation + GET retrieval
  5. Atomic rescheduling + atomic cancellation
  6. 4-way concurrent booking test proving only 1 request claims a single-capacity slot
Then cleanly stops the server and drops the temporary schema without touching public tables.
#>

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
$ServerScript = Join-Path $RepoRoot "scripts\demo_isolated_server.py"
$BaseUrl = "http://127.0.0.1:8010"
$BootstrapKey = if ($env:DEMO_AUTH_BOOTSTRAP_KEY) { $env:DEMO_AUTH_BOOTSTRAP_KEY } else { "careloop-synth-demo-bootstrap-dev-only" }

Write-Host "Starting isolated Phase 3 demo server..."
$ServerOut = Join-Path $env:TEMP "careloop_demo_out.log"
$ServerErr = Join-Path $env:TEMP "careloop_demo_err.log"
if (Test-Path $ServerOut) { Remove-Item $ServerOut -Force }
if (Test-Path $ServerErr) { Remove-Item $ServerErr -Force }

$ServerProc = Start-Process -FilePath $PythonExe -ArgumentList "`"$ServerScript`" --host 127.0.0.1 --port 8010" -RedirectStandardOutput $ServerOut -RedirectStandardError $ServerErr -PassThru -NoNewWindow

try {
    $Ready = $false
    for ($i = 0; $i -lt 90; $i++) {
        if ($ServerProc.HasExited) {
            $errText = if (Test-Path $ServerErr) { Get-Content $ServerErr -Raw } else { "" }
            throw "Demo server exited early: $errText"
        }
        try {
            $health = Invoke-RestMethod -Uri "$BaseUrl/health" -Method Get -TimeoutSec 2
            if ($health.status -eq "ok") {
                $Ready = $true
                break
            }
        } catch {
            Start-Sleep -Seconds 1
        }
    }
    if (-not $Ready) { throw "Timed out waiting for isolated demo server." }

    Write-Host "`n1. Hospital Discovery"
    $hospitals = Invoke-RestMethod -Uri "$BaseUrl/api/v1/hospitals?code=NAVACARE-BLR-SYNTH" -Method Get
    $hospital = $hospitals.items[0]
    Write-Host ("   Hospital: {0} ({1})" -f $hospital.name, $hospital.id)

    Write-Host "`n2. Synthetic Demo Staff Authentication"
    $tokenResp = Invoke-RestMethod -Uri "$BaseUrl/api/v1/auth/demo-token" -Method Post -Headers @{ "X-Demo-Bootstrap-Key" = $BootstrapKey } -ContentType "application/json" -Body (@{
        hospital_code = "NAVACARE-BLR-SYNTH"
        actor_type = "STAFF"
        staff_code = "STF-SYN-001"
    } | ConvertTo-Json)
    $AuthHeaders = @{ "Authorization" = "Bearer $($tokenResp.access_token)" }
    Write-Host ("   Authenticated role: {0} (mode={1})" -f $tokenResp.role, $tokenResp.auth_mode)

    Write-Host "`n3. Patient Registration & Identification"
    $randDigits = (Get-Random -Minimum 100000 -Maximum 999999)
    $patientPhone = "+919800$randDigits"
    $regResp = Invoke-RestMethod -Uri "$BaseUrl/api/v1/patients" -Method Post -Headers $AuthHeaders -ContentType "application/json" -Body (@{
        hospital_id = $hospital.id
        full_name = "Kavya Demo (Synthetic)"
        phone = $patientPhone
        date_of_birth = "1993-07-14"
        preferred_language = "en"
        consents = @(@{
            consent_type = "APPOINTMENT_ORCHESTRATION"
            status = "GRANTED"
            policy_version = "v1"
            channel = "DESK"
        })
    } | ConvertTo-Json -Depth 4)
    $patient = $regResp.patient
    Write-Host ("   Registered patient: {0} | MRN={1}" -f $patient.id, $patient.mrn)

    $idResp = Invoke-RestMethod -Uri "$BaseUrl/api/v1/patients/identify" -Method Post -Headers $AuthHeaders -ContentType "application/json" -Body (@{
        hospital_id = $hospital.id
        phone = $patientPhone
        date_of_birth = "1993-07-14"
    } | ConvertTo-Json)
    Write-Host ("   Identified: verified={0} level={1}" -f $idResp.verified, $idResp.verification_level)

    Write-Host "`n4. Department, Doctor & Slot Selection"
    $depts = Invoke-RestMethod -Uri "$BaseUrl/api/v1/departments?hospital_id=$($hospital.id)&code=CARDIO" -Method Get
    $dept = $depts.items[0]
    $docs = Invoke-RestMethod -Uri "$BaseUrl/api/v1/doctors?hospital_id=$($hospital.id)&department_id=$($dept.id)" -Method Get
    $doc = $docs.items[0]
    $slots = Invoke-RestMethod -Uri "$BaseUrl/api/v1/slots?hospital_id=$($hospital.id)&doctor_id=$($doc.id)" -Method Get
    $slot1 = $slots.items[0]
    $slot2 = $slots.items[1]
    Write-Host ("   Dept={0} | Doctor={1} | Slot1={2}" -f $dept.name, $doc.full_name, $slot1.slot_start)

    Write-Host "`n5. Atomic Appointment Booking & Readback"
    $bookResp = Invoke-RestMethod -Uri "$BaseUrl/api/v1/appointments" -Method Post -Headers ($AuthHeaders + @{ "Idempotency-Key" = "demo-book-$randDigits" }) -ContentType "application/json" -Body (@{
        hospital_id = $hospital.id
        patient_id = $patient.id
        department_id = $dept.id
        doctor_id = $doc.id
        slot_id = $slot1.id
        reason_for_visit = "Cardiology baseline consultation"
    } | ConvertTo-Json)
    $appt1 = $bookResp.appointment
    Write-Host ("   Booked Ref={0} | Verified={1} | Status={2} | SlotStatus={3}" -f $appt1.booking_reference, $bookResp.verified, $appt1.status, $appt1.slot.status)

    $fetched = Invoke-RestMethod -Uri "$BaseUrl/api/v1/appointments/$($appt1.id)" -Method Get -Headers $AuthHeaders
    Write-Host ("   GET Readback Ref={0} | Status={1}" -f $fetched.booking_reference, $fetched.status)

    Write-Host "`n6. Atomic Rescheduling"
    $reschedResp = Invoke-RestMethod -Uri "$BaseUrl/api/v1/appointments/$($appt1.id)/reschedule" -Method Post -Headers ($AuthHeaders + @{ "Idempotency-Key" = "demo-resched-$randDigits" }) -ContentType "application/json" -Body (@{
        new_slot_id = $slot2.id
        reason = "Afternoon preferred"
    } | ConvertTo-Json)
    $appt2 = $reschedResp.appointment
    Write-Host ("   Rescheduled: OldStatus={0} ReleasedSlot={1} -> NewRef={2} NewSlot={3}" -f $reschedResp.previous_status, $reschedResp.released_slot_id, $appt2.booking_reference, $appt2.slot.id)

    Write-Host "`n7. Atomic Cancellation"
    $cancelResp = Invoke-RestMethod -Uri "$BaseUrl/api/v1/appointments/$($appt2.id)/cancel" -Method Post -Headers ($AuthHeaders + @{ "Idempotency-Key" = "demo-cancel-$randDigits" }) -ContentType "application/json" -Body (@{
        cancellation_reason = "Demonstration complete"
    } | ConvertTo-Json)
    Write-Host ("   Cancelled Status={0} | ReleasedSlot={1} | SlotStatus={2}" -f $cancelResp.appointment.status, $cancelResp.released_slot_id, $cancelResp.appointment.slot.status)

    Write-Host "`n8. 4-Way Concurrent Single-Capacity Slot Booking Proof"
    $concPatients = @()
    for ($k = 1; $k -le 4; $k++) {
        $p = Invoke-RestMethod -Uri "$BaseUrl/api/v1/patients" -Method Post -Headers $AuthHeaders -ContentType "application/json" -Body (@{
            hospital_id = $hospital.id
            full_name = "Concurrent Demo $k (Synthetic)"
            phone = "+919700$randDigits$k"
        } | ConvertTo-Json)
        $concPatients += $p.patient.id
    }
    $targetSlot = $slots.items[2]
    $pool = [runspacefactory]::CreateRunspacePool(1, 4)
    $pool.Open()
    $tasks = @()
    $scriptBlock = {
        param($url, $token, $hId, $patId, $dId, $docId, $sId, $idx, $seedRand)
        try {
            $resp = Invoke-WebRequest -Uri "$url/api/v1/appointments" -Method Post -Headers @{
                "Authorization" = "Bearer $token"
                "Idempotency-Key" = "demo-conc-$seedRand-$idx"
            } -ContentType "application/json" -Body (@{
                hospital_id = $hId
                patient_id = $patId
                department_id = $dId
                doctor_id = $docId
                slot_id = $sId
            } | ConvertTo-Json) -UseBasicParsing
            return [int]$resp.StatusCode
        } catch {
            if ($_.Exception.Response) {
                return [int]$_.Exception.Response.StatusCode.value__
            }
            return 500
        }
    }
    try {
        for ($k = 0; $k -lt 4; $k++) {
            $ps = [powershell]::Create()
            $ps.RunspacePool = $pool
            [void]$ps.AddScript($scriptBlock).AddArgument($BaseUrl).AddArgument($tokenResp.access_token).AddArgument($hospital.id).AddArgument($concPatients[$k]).AddArgument($dept.id).AddArgument($doc.id).AddArgument($targetSlot.id).AddArgument($k).AddArgument($randDigits)
            $tasks += [PSCustomObject]@{ PowerShell = $ps; Handle = $ps.BeginInvoke() }
        }
        $codes = @()
        foreach ($t in $tasks) {
            $codes += $t.PowerShell.EndInvoke($t.Handle)
            $t.PowerShell.Dispose()
        }
    } finally {
        $pool.Close()
        $pool.Dispose()
    }
    $okCount = ($codes | Where-Object { $_ -eq 201 }).Count
    $conflictCount = ($codes | Where-Object { $_ -eq 409 }).Count
    Write-Host ("   Concurrent results: 201_Created={0}, 409_Conflict={1}, RawCodes=({2})" -f $okCount, $conflictCount, ($codes -join ","))
    if ($okCount -ne 1 -or $conflictCount -ne 3) {
        throw "Concurrency invariant failed!"
    }
    Write-Host "`nPhase 3 demonstration completed successfully."
}
finally {
    if ($ServerProc -and -not $ServerProc.HasExited) {
        Stop-Process -Id $ServerProc.Id -Force -ErrorAction SilentlyContinue
        Wait-Process -Id $ServerProc.Id -Timeout 10 -ErrorAction SilentlyContinue
    }
}
