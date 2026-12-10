"""Reusable headless Chrome CDP browser verification for CareLoop AI Phase 8.

Reads runtime configuration from backend/.env via app.core.config (never embeds secrets).
Runs against an isolated temporary PostgreSQL schema via scripts/demo_isolated_server.py
and Vite preview (port 4173). Never mutates public demonstration tables.

Usage:
    python scripts/verify_phase8_browser.py --scenario all
    python scripts/verify_phase8_browser.py --scenario voice_and_booking
    python scripts/verify_phase8_browser.py --scenario recovery_and_staff
    python scripts/verify_phase8_browser.py --check-public-only
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_DIR = REPO_ROOT / "frontend"
sys.path.insert(0, str(BACKEND_DIR))

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool
import websockets

from app.core.config import get_settings
from app.db.session import normalize_database_url


def _find_browser_exe() -> str:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if Path(path).exists():
            return path
    found = shutil.which("chrome") or shutil.which("msedge")
    if found:
        return found
    raise RuntimeError("No Chromium/Edge browser executable found for CDP checks.")


class CDPClient:
    """Minimal WebSocket Chrome DevTools Protocol client."""

    def __init__(self, ws_url: str) -> None:
        self.ws_url = ws_url
        self.ws = None
        self._id = 0
        self.console_errors: list[str] = []

    async def connect(self) -> None:
        self.ws = await websockets.connect(self.ws_url, max_size=16 * 1024 * 1024)
        await self.send("Page.enable")
        await self.send("Runtime.enable")
        await self.send("DOM.enable")

    async def close(self) -> None:
        if self.ws:
            await self.ws.close()

    async def send(self, method: str, params: dict | None = None) -> dict:
        assert self.ws is not None
        self._id += 1
        req_id = self._id
        await self.ws.send(
            json.dumps({"id": req_id, "method": method, "params": params or {}})
        )
        while True:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=30.0)
            msg = json.loads(raw)
            if msg.get("method") == "Runtime.exceptionThrown":
                self.console_errors.append(json.dumps(msg["params"]))
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error on {method}: {msg['error']}")
                return msg.get("result", {})

    async def eval_js(self, expr: str):
        res = await self.send(
            "Runtime.evaluate",
            {"expression": expr, "awaitPromise": True, "returnByValue": True},
        )
        exc = res.get("exceptionDetails")
        if exc:
            raise RuntimeError(f"JS exception: {json.dumps(exc)}")
        return res.get("result", {}).get("value")

    async def wait_for(
        self, predicate_js: str, *, timeout: float = 30.0, desc: str = "condition"
    ):
        deadline = time.time() + timeout
        while time.time() < deadline:
            val = await self.eval_js(predicate_js)
            if val:
                return val
            await asyncio.sleep(0.25)
        body_text = await self.eval_js(
            "document.body ? document.body.innerText.slice(0, 2000) : ''"
        )
        raise TimeoutError(
            f"Timed out waiting for {desc}. ConsoleErrors={self.console_errors}. Body preview:\n{body_text}"
        )

    async def navigate(self, url: str) -> None:
        await self.send("Page.navigate", {"url": url})
        await self.wait_for("document.readyState === 'complete'", desc=f"load {url}")

    async def capture_screenshot(self, out_path: Path) -> None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        res = await self.send("Page.captureScreenshot", {"format": "png"})
        out_path.write_bytes(base64.b64decode(res["data"]))

    async def set_viewport(self, width: int, height: int) -> None:
        await self.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": width < 600,
            },
        )


async def _sign_in_modal(
    cdp: CDPClient,
    *,
    bootstrap_key: str,
    actor_type: str,
    staff_code: str = "STF-SYN-002",
) -> None:
    await cdp.eval_js(
        "(() => { const b = Array.from(document.querySelectorAll('button')).find(x => x.innerText.includes('Sign Out')); if (b) b.click(); })()"
    )
    await cdp.wait_for(
        "Array.from(document.querySelectorAll('button')).some(b => b.innerText.includes('Demo Sign-In'))",
        desc="Demo Sign-In button ready",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Demo Sign-In')).click()"
    )
    await cdp.wait_for(
        "document.querySelector('.modal-panel input[type=\"password\"]') !== null",
        desc="Auth modal open",
    )
    if actor_type == "STAFF":
        await cdp.eval_js(
            """(() => {
                const roleSel = document.querySelector('.modal-panel select');
                const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set;
                setter.call(roleSel, 'STAFF');
                roleSel.dispatchEvent(new Event('change', { bubbles: true }));
            })()"""
        )
        await asyncio.sleep(0.1)
        await cdp.eval_js(
            f"""(() => {{
                const selects = document.querySelectorAll('.modal-panel select');
                const setter = Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set;
                setter.call(selects[1], {json.dumps(staff_code)});
                selects[1].dispatchEvent(new Event('change', {{ bubbles: true }}));
            }})()"""
        )
    await asyncio.sleep(0.1)
    await cdp.eval_js(
        f"""(() => {{
            const inp = document.querySelector('.modal-panel input[type="password"]');
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, {json.dumps(bootstrap_key)});
            inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }})()"""
    )
    await asyncio.sleep(0.1)
    await cdp.eval_js(
        "document.querySelector('.modal-panel form button[type=\"submit\"]').click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('Sign Out')",
        desc=f"{actor_type} signed in",
    )


async def _run_voice_and_booking(cdp: CDPClient, bootstrap_key: str) -> None:
    shots = REPO_ROOT / "docs" / "screenshots"
    await cdp.set_viewport(1440, 900)
    await cdp.navigate("http://127.0.0.1:4173/")
    await cdp.wait_for(
        "document.body.innerText.includes('Every conversation.') && Array.from(document.images).every(i => i.complete && i.naturalWidth > 0)",
        desc="Redesigned homepage hero + all images loaded",
    )
    assert await cdp.eval_js(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    ), "Desktop 1440 horizontal overflow"
    await cdp.capture_screenshot(shots / "page-01-home-desktop.png")

    await cdp.set_viewport(768, 1024)
    await asyncio.sleep(0.25)
    assert await cdp.eval_js(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    ), "Tablet 768 horizontal overflow"
    await cdp.capture_screenshot(shots / "page-01-home-tablet.png")

    await cdp.set_viewport(390, 844)
    await asyncio.sleep(0.25)
    assert await cdp.eval_js(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    ), "Mobile 390 horizontal overflow"
    await cdp.capture_screenshot(shots / "page-01-home-mobile.png")

    await cdp.set_viewport(1440, 900)
    for route, filename, text_check in [
        ("/how-it-works", "page-02-how-it-works.png", "How CareLoop turns ambiguous patient voice calls"),
        ("/features", "page-03-features.png", "Three architectural guarantees"),
        ("/about", "page-11-about.png", "Why reliable hospital transactions matter."),
    ]:
        await cdp.navigate(f"http://127.0.0.1:4173{route}")
        await cdp.wait_for(
            f"document.body.innerText.includes({json.dumps(text_check)}) && Array.from(document.images).every(i => i.complete && i.naturalWidth > 0)",
            desc=f"{route} images & content loaded",
        )
        assert await cdp.eval_js(
            "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
        ), f"Horizontal overflow on {route}"
        await cdp.capture_screenshot(shots / filename)

    await cdp.navigate("http://127.0.0.1:4173/")
    await _sign_in_modal(cdp, bootstrap_key=bootstrap_key, actor_type="PATIENT")
    print("[PASS] Homepage (1440/768/390) + editorial pages + images + patient sign-in")

    await cdp.eval_js(
        "Array.from(document.querySelectorAll('a')).find(a => a.innerText.includes('Talk to CareLoop')).click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('AI Patient Receptionist.')",
        desc="Receptionist page loaded",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Start Voice Session')).click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('NavaCare General Hospital')",
        timeout=30.0,
        desc="Voice WAV greeting active",
    )
    print("[PASS] Voice session started + WAV greeting playback active")

    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.trim() === 'Speak').click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('Listening via browser microphone')",
        desc="Mic recording started",
    )
    await asyncio.sleep(0.7)
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Stop & Send')).click()"
    )
    await cdp.wait_for(
        "!document.body.innerText.includes('Transcribing audio')",
        timeout=30.0,
        desc="Mic WAV turn processed",
    )
    print("[PASS] Browser WAV microphone recording + turn submission verified")

    async def send_chat(msg: str) -> None:
        await cdp.eval_js(
            f"""(() => {{
                const inp = document.querySelector('input[placeholder*="Text input fallback"]');
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                setter.call(inp, {json.dumps(msg)});
                inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
            }})()"""
        )
        await asyncio.sleep(0.1)
        await cdp.eval_js(
            "document.querySelector('input[placeholder*=\"Text input fallback\"]').form.querySelector('button[type=\"submit\"]').click()"
        )
        await asyncio.sleep(0.25)
        await cdp.wait_for(
            "!document.body.innerText.includes('Checking clinical safety')",
            timeout=30.0,
            desc=f"chat turn {msg}",
        )

    await send_chat("Book Cardiology")
    await cdp.wait_for("document.body.innerText.includes('DOCTOR_SELECTION')", desc="doctor selection")
    await send_chat("1")
    await cdp.wait_for("document.body.innerText.includes('SLOT_SELECTION')", desc="slot selection")
    await send_chat("1")
    await cdp.wait_for(
        "document.body.textContent.includes('Explicit Confirmation Required')",
        desc="explicit confirmation card",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Confirm & Commit')).click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('Verified Appointment Confirmed') && document.body.innerText.includes('CL-')",
        timeout=30.0,
        desc="verified booking confirmation card",
    )
    await cdp.capture_screenshot(shots / "page-04-receptionist.png")
    print("[PASS] Patient booking flow + Verified Appointment Confirmed card rendered")

    # Direct Slot Booking (/booking) -> Confirmation (/confirmation) + Screenshot (pick Dr. Vikramaditya Rao to avoid active-appointment-with-same-doctor rule)
    await cdp.navigate("http://127.0.0.1:4173/booking")
    await cdp.wait_for(
        "Array.from(document.querySelectorAll('button')).some(b => b.innerText.includes('Dr. Vikramaditya Rao'))",
        timeout=25.0,
        desc="Doctor 2 visible in /booking",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Dr. Vikramaditya Rao')).click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('Doctor: Dr. Vikramaditya Rao') && Array.from(document.querySelectorAll('button')).some(b => b.innerText.includes('Status: AVAILABLE'))",
        timeout=25.0,
        desc="Available slot loaded in /booking",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Status: AVAILABLE')).click()"
    )
    await cdp.eval_js(
        "document.querySelector('input[type=\"checkbox\"]').click()"
    )
    await cdp.capture_screenshot(shots / "page-05-booking.png")
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Confirm & Verify Appointment')).click()"
    )
    await cdp.wait_for(
        "window.location.pathname.includes('/confirmation') && document.body.textContent.includes('Verified Booking Record') && !document.body.innerText.includes('Checking...') && document.body.innerText.includes('Transaction & Recovery Proof')",
        timeout=25.0,
        desc="/confirmation verified booking proof",
    )
    await cdp.capture_screenshot(shots / "page-06-confirmation.png")
    print("[PASS] Direct Appointment Booking (/booking) -> Appointment Confirmation (/confirmation) verified")


async def _run_recovery_and_staff(cdp: CDPClient, bootstrap_key: str) -> None:
    shots = REPO_ROOT / "docs" / "screenshots"
    await cdp.set_viewport(1440, 900)
    await cdp.navigate("http://127.0.0.1:4173/")
    await cdp.wait_for(
        "document.body.innerText.includes('Every conversation.')",
        desc="Landing page loaded",
    )

    # Seed a patient handoff + fault-injected AFTER_COMMIT_BEFORE_READBACK action + synced embeddings in isolated server
    async with httpx.AsyncClient(timeout=30.0) as http:
        pat_tok_resp = await http.post(
            "http://127.0.0.1:8000/api/v1/auth/demo-token",
            headers={"X-Demo-Bootstrap-Key": bootstrap_key},
            json={
                "hospital_code": "NAVACARE-BLR-SYNTH",
                "actor_type": "PATIENT",
                "mrn": "MRN-SYN-1001",
                "phone": "+91-90000-10001",
            },
        )
        assert pat_tok_resp.status_code == 200
        pat_hdrs = {"Authorization": f"Bearer {pat_tok_resp.json()['access_token']}"}
        hosp_id = pat_tok_resp.json()["hospital_id"]

        # Patient creates persistent handoff via conversation API
        c_hoff = await http.post(
            "http://127.0.0.1:8000/api/v1/conversations",
            headers=pat_hdrs,
            json={"initial_message": "Please let me speak to human staff", "message_id": "p8-hoff"},
        )
        assert c_hoff.status_code == 201

        # Staff signs in to create an isolated fault-injected PENDING_VERIFICATION action
        stf_tok_resp = await http.post(
            "http://127.0.0.1:8000/api/v1/auth/demo-token",
            headers={"X-Demo-Bootstrap-Key": bootstrap_key},
            json={
                "hospital_code": "NAVACARE-BLR-SYNTH",
                "actor_type": "STAFF",
                "staff_code": "STF-SYN-002",
            },
        )
        assert stf_tok_resp.status_code == 200
        stf_hdrs = {"Authorization": f"Bearer {stf_tok_resp.json()['access_token']}"}

        # Sync embeddings in isolated schema + verify RAG API works
        sync_r = await http.post(
            "http://127.0.0.1:8000/api/v1/knowledge/embeddings/sync",
            headers=stf_hdrs,
            json={},
        )
        assert sync_r.status_code == 200

        depts = (await http.get(f"http://127.0.0.1:8000/api/v1/departments?hospital_id={hosp_id}")).json()["items"]
        gen_dept = next(d for d in depts if d["code"] == "GEN-MED")
        docs = (await http.get(f"http://127.0.0.1:8000/api/v1/doctors?hospital_id={hosp_id}&department_id={gen_dept['id']}")).json()["items"]
        slots = (await http.get(f"http://127.0.0.1:8000/api/v1/slots?hospital_id={hosp_id}&doctor_id={docs[0]['id']}")).json()["items"]
        p_id_res = (
            await http.post(
                "http://127.0.0.1:8000/api/v1/patients/identify",
                headers=stf_hdrs,
                json={"hospital_id": hosp_id, "mrn": "MRN-SYN-1005", "date_of_birth": "1966-07-30"},
            )
        ).json()
        c_rec = (
            await http.post(
                "http://127.0.0.1:8000/api/v1/conversations",
                headers=stf_hdrs,
                json={"initial_message": "Hello"},
            )
        ).json()
        fault_res = await http.post(
            "http://127.0.0.1:8000/api/v1/appointments",
            headers={
                **stf_hdrs,
                "Idempotency-Key": f"p8-fault-{uuid.uuid4().hex[:8]}",
                "X-CareLoop-Fault": "AFTER_COMMIT_BEFORE_READBACK",
            },
            json={
                "hospital_id": hosp_id,
                "patient_id": p_id_res["patient"]["id"],
                "department_id": gen_dept["id"],
                "doctor_id": docs[0]["id"],
                "slot_id": slots[0]["id"],
                "journey_id": c_rec["journey_id"],
                "channel": "WEB",
            },
        )
        assert fault_res.status_code == 503
        fault_action_id = fault_res.json()["error"]["details"]["action_intent_id"]

    # Sign in as Patient in browser first to verify Knowledge Center (/knowledge) + Receptionist RAG
    await _sign_in_modal(cdp, bootstrap_key=bootstrap_key, actor_type="PATIENT")
    await cdp.navigate("http://127.0.0.1:4173/knowledge")
    await cdp.wait_for(
        "document.body.innerText.includes('Hospital Knowledge Center.') && document.querySelector('input[placeholder*=\"ICU visiting hours\"]') !== null",
        desc="Knowledge Center loaded",
    )
    await cdp.eval_js(
        """(() => {
            const inp = document.querySelector('input[placeholder*="ICU visiting hours"]');
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, 'What are the ICU visiting hours and attendant rules?');
            inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()"""
    )
    await asyncio.sleep(0.1)
    await cdp.eval_js(
        "document.querySelector('input[placeholder*=\"ICU visiting hours\"]').form.querySelector('button[type=\"submit\"]').click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('Cited Knowledge Sources') && document.body.innerText.includes('SYNTH-SOP-VIS-v1')",
        timeout=30.0,
        desc="Knowledge Center RAG sources rendered",
    )
    await cdp.capture_screenshot(shots / "page-07-knowledge.png")

    await cdp.navigate("http://127.0.0.1:4173/receptionist")
    await cdp.wait_for(
        "document.querySelector('input[placeholder*=\"Text input fallback\"]') !== null",
        desc="Receptionist input ready",
    )
    await cdp.eval_js(
        """(() => {
            const inp = document.querySelector('input[placeholder*="Text input fallback"]');
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, 'What are the ICU visiting hours and attendant rules?');
            inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()"""
    )
    await asyncio.sleep(0.1)
    await cdp.eval_js(
        "document.querySelector('input[placeholder*=\"Text input fallback\"]').form.querySelector('button[type=\"submit\"]').click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('Approved Hospital Sources') && document.body.innerText.includes('SYNTH-SOP-VIS-v1')",
        timeout=30.0,
        desc="Grounded RAG source card rendered",
    )
    print("[PASS] Patient RAG policy query + Approved Hospital Sources card verified")

    # Sign out & sign in as Staff Coordinator (STF-SYN-002)
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Sign Out')).click()"
    )
    await _sign_in_modal(
        cdp, bootstrap_key=bootstrap_key, actor_type="STAFF", staff_code="STF-SYN-002"
    )
    print("[PASS] Staff Coordinator (STF-SYN-002) signed in via modal")

    # Reliability Lab: Inspect live ActionIntent PENDING RECONCILIATION timeline
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('a')).find(a => a.innerText.includes('Reliability Lab')).click()"
    )
    await cdp.wait_for(
        "document.querySelector('input[placeholder*=\"ActionIntent UUID\"]') !== null",
        desc="Reliability Lab input mounted",
    )
    await cdp.eval_js(
        f"""(() => {{
            const inp = document.querySelector('input[placeholder*="ActionIntent UUID"]');
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, {json.dumps(fault_action_id)});
            inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }})()"""
    )
    await asyncio.sleep(0.15)
    await cdp.eval_js(
        "document.querySelector('input[placeholder*=\"ActionIntent UUID\"]').form.querySelector('button[type=\"submit\"]').click()"
    )
    await cdp.wait_for(
        "document.body.textContent.includes('PENDING RECONCILIATION')",
        timeout=25.0,
        desc="Pending reconciliation timeline rendered",
    )
    await cdp.capture_screenshot(shots / "page-10-lab.png")

    await cdp.navigate("http://127.0.0.1:4173/ledger")
    await cdp.wait_for(
        "document.querySelector('input[placeholder*=\"Action Intent UUID\"]') !== null",
        desc="Recovery Ledger page mounted",
    )
    await cdp.eval_js(
        f"""(() => {{
            const inp = document.querySelector('input[placeholder*="Action Intent UUID"]');
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(inp, {json.dumps(fault_action_id)});
            inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }})()"""
    )
    await asyncio.sleep(0.15)
    await cdp.eval_js(
        "document.querySelector('input[placeholder*=\"Action Intent UUID\"]').form.querySelector('button[type=\"submit\"]').click()"
    )
    await cdp.wait_for(
        "document.body.textContent.includes('PENDING RECONCILIATION')",
        timeout=25.0,
        desc="Recovery Ledger page timeline rendered",
    )
    await cdp.capture_screenshot(shots / "page-09-ledger.png")
    print("[PASS] Reliability Lab + Recovery Ledger (/ledger) live PENDING RECONCILIATION verified")

    # Staff Command Center: Acknowledge & Resolve Handoff + Recovery Ledger Reconciliation
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('a')).find(a => a.innerText.includes('Staff Portal')).click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('Accountable Handoff Queue') && document.body.innerText.includes('PATIENT_REQUESTED_HUMAN')",
        timeout=25.0,
        desc="Staff Command Center handoff queue loaded",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('PATIENT_REQUESTED_HUMAN')).click()"
    )
    await cdp.wait_for(
        "Array.from(document.querySelectorAll('button')).some(b => b.innerText.includes('Acknowledge Task'))",
        desc="Handoff detail panel opened",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Acknowledge Task')).click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('Already Acknowledged')",
        timeout=25.0,
        desc="Handoff acknowledged in DOM",
    )
    await cdp.eval_js(
        """(() => {
            const ta = document.querySelector('textarea[placeholder*="Resolution notes"]');
            const setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
            setter.call(ta, 'Resolved in Phase 8 browser Staff Command Center.');
            ta.dispatchEvent(new Event('input', { bubbles: true }));
        })()"""
    )
    await cdp.wait_for(
        "(() => { const b = Array.from(document.querySelectorAll('button')).find(x => x.innerText.includes('Resolve Handoff')); return b && !b.disabled; })()",
        timeout=20.0,
        desc="Resolve Handoff button enabled",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Resolve Handoff')).click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('HANDOFF_RESOLVED')",
        timeout=25.0,
        desc="Handoff resolved with audit history",
    )
    await cdp.capture_screenshot(shots / "page-08-staff.png")
    print("[PASS] Staff Command Center acknowledge + resolve + audit history verified")

    # Recovery Ledger tab -> manual reconciliation -> VERIFIED COMMITTED
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Recovery Ledger')).click()"
    )
    await cdp.wait_for(
        "document.body.innerText.includes('PostgreSQL Recovery Ledger') && Array.from(document.querySelectorAll('button')).some(b => b.innerText.includes('Trigger Retry'))",
        timeout=20.0,
        desc="Recovery Ledger task visible",
    )
    await cdp.eval_js(
        "Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('Trigger Retry')).click()"
    )
    await cdp.wait_for(
        "document.body.textContent.includes('VERIFIED COMMITTED')",
        timeout=25.0,
        desc="Recovery reconciled to VERIFIED COMMITTED",
    )
    print("[PASS] Staff Recovery Ledger manual reconciliation -> VERIFIED COMMITTED verified")


async def run_cdp_suite(scenario: str, bootstrap_key: str) -> None:
    browser_exe = _find_browser_exe()
    user_data = tempfile.mkdtemp(prefix="careloop_cdp_")
    cdp_port = 9229
    proc = subprocess.Popen(
        [
            browser_exe,
            "--headless=new",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={user_data}",
            "--no-first-run",
            "--no-default-browser-check",
            "--use-fake-ui-for-media-stream",
            "--use-fake-device-for-media-stream",
            "--autoplay-policy=no-user-gesture-required",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ws_url = None
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json") as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                    page = next((t for t in targets if t.get("type") == "page"), None)
                    if page:
                        ws_url = page["webSocketDebuggerUrl"]
                        break
            except Exception:
                time.sleep(0.25)
        if not ws_url:
            raise RuntimeError("Headless browser CDP did not start.")

        cdp = CDPClient(ws_url)
        await cdp.connect()
        try:
            if scenario in {"all", "voice_and_booking"}:
                await _run_voice_and_booking(cdp, bootstrap_key)
            if scenario in {"all", "recovery_and_staff"}:
                await _run_recovery_and_staff(cdp, bootstrap_key)
            assert not cdp.console_errors, f"Browser runtime JS errors: {cdp.console_errors}"
        finally:
            await cdp.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(user_data, ignore_errors=True)


def check_public_and_cleanup_temp_p8(db_url: str) -> None:
    eng = create_engine(db_url, poolclass=NullPool, connect_args={"connect_timeout": 10})
    try:
        with eng.connect() as conn:
            row = conn.execute(
                text("SELECT count(*), count(embedding) FROM public.knowledge_chunks")
            ).one()
            print(f"PUBLIC_KNOWLEDGE_CHUNKS: total={row[0]}, embedded={row[1]}")
            leftover = conn.execute(
                text(
                    "SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE 'careloop_demo_%' OR schema_name LIKE 'careloop_test_%'"
                )
            ).scalars().all()
            if leftover:
                print(f"CLEANING_LEFTOVER_P8_SCHEMAS: {leftover}")
                for sch in leftover:
                    conn.execute(text(f'DROP SCHEMA IF EXISTS "{sch}" CASCADE'))
                conn.commit()
            else:
                print("LEFTOVER_P8_SCHEMAS: []")
    finally:
        eng.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="CareLoop AI Phase 8 browser E2E verification")
    parser.add_argument(
        "--scenario",
        choices=["all", "voice_and_booking", "recovery_and_staff"],
        default="recovery_and_staff",
    )
    parser.add_argument("--check-public-only", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    assert settings.database_url is not None
    db_url = normalize_database_url(settings.database_url.get_secret_value())
    check_public_and_cleanup_temp_p8(db_url)
    if args.check_public_only:
        return

    bootstrap_key = settings.demo_auth_bootstrap_key.get_secret_value()
    schema_name = f"careloop_demo_p8_{uuid.uuid4().hex[:8]}"

    api_proc = subprocess.Popen(
        [
            str(BACKEND_DIR / ".venv" / "Scripts" / "python.exe"),
            str(REPO_ROOT / "scripts" / "demo_isolated_server.py"),
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
            "--schema",
            schema_name,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    vite_proc = None
    try:
        ready = False
        logs: list[str] = []
        assert api_proc.stdout is not None
        deadline = time.time() + 120
        while time.time() < deadline:
            line = api_proc.stdout.readline()
            if not line:
                break
            logs.append(line.rstrip())
            if "CARELOOP_DEMO_READY" in line:
                ready = True
                break
        if not ready:
            raise RuntimeError("Isolated FastAPI server failed to start:\n" + "\n".join(logs[-25:]))

        vite_proc = subprocess.Popen(
            ["cmd", "/c", "npm", "run", "preview", "--", "--host", "127.0.0.1", "--port", "4173"],
            cwd=str(FRONTEND_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        vite_ready = False
        for _ in range(40):
            try:
                with urllib.request.urlopen("http://127.0.0.1:4173/", timeout=2) as r:
                    if r.status == 200:
                        vite_ready = True
                        break
            except Exception:
                time.sleep(0.25)
        if not vite_ready:
            raise RuntimeError("Vite preview server did not become ready.")

        asyncio.run(run_cdp_suite(args.scenario, bootstrap_key))
        print(f"\nPHASE 8 BROWSER SCENARIO '{args.scenario}' PASSED!")
    finally:
        if vite_proc is not None:
            vite_proc.terminate()
            try:
                vite_proc.wait(timeout=5)
            except Exception:
                vite_proc.kill()
        api_proc.terminate()
        try:
            api_proc.wait(timeout=10)
        except Exception:
            api_proc.kill()
        eng = create_engine(db_url, poolclass=NullPool, connect_args={"connect_timeout": 10})
        try:
            with eng.connect() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
                conn.commit()
        finally:
            eng.dispose()


if __name__ == "__main__":
    main()
