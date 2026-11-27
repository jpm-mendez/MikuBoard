#Requires AutoHotkey v2.0
#SingleInstance Force

; ─── State ───────────────────────────────────────────────────────────────────
global enabled  := false
global running  := false
global lastRun  := 0
COOLDOWN_MS     := 1000   ; 1 second lockout between activations

; ─── Middle Mouse → Toggle ────────────────────────────────────────────────────
MButton:: {
    global enabled
    enabled := !enabled
    TrayTip(enabled ? "Macro ON" : "Macro OFF", "Scroll Macro", 1)
    ToolTip(enabled ? "● ON" : "○ OFF")
    SetTimer(() => ToolTip(), -1500)
}

; ─── Scroll Down → Sequence ──────────────────────────────────────────────────
WheelDown:: {
    global enabled, running, lastRun, COOLDOWN_MS

    ; Pass through if disabled
    if !enabled {
        Send("{WheelDown}")
        return
    }

    ; Guard: skip if already running OR within cooldown window
    now := A_TickCount
    if (running || (now - lastRun) < COOLDOWN_MS)
        return

    running := true
    lastRun := now

    ; ── Sequence ─────────────────────────────────────────
    Send("{Space down}") , Sleep(50)  , Send("{Space up}")
    Send("{F down}")     , Sleep(70)  , Send("{F up}")
    Send("{Space down}") , Sleep(60)  , Send("{Space up}")
    Send("{F down}")     , Sleep(50)  , Send("{F up}")
    ; ─────────────────────────────────────────────────────

    running := false
}
