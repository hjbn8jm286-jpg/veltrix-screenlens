#![no_std]

//! V-Lens Dialogue 0.0.2 VOS `no_std` inline IPC protocol & SDK wire contract.
//!
//! Unimplemented VOS kernel/system interfaces (admin principal binding, VOS native
//! audio subsystem, VOS TLS/Federation relay) MUST fail closed with DENIED / UNSUPPORTED
//! and are explicitly flagged as `UNIMPLEMENTED_IN_VOS`.

pub const TAG: u64 = 0x564c_454e_5300_0002;
pub const SIZE: usize = 48;
pub const VERSION: [u8; 3] = [0, 0, 2];

// Implemented EL0 protocol operations (local IPC surface).
pub const OP_HELLO: u32 = 1;
pub const OP_CAPS: u32 = 2;
pub const OP_STATUS: u32 = 3;
pub const OP_STOP: u32 = 4;          // Fails closed (DENIED): no kernel admin principal binding yet.
pub const OP_APP_REGISTER: u32 = 5;  // Register calling EL0 app bound to kernel-filled sender_pid.
pub const OP_INVITE_POLL: u32 = 6;   // Poll pending meeting invitation for registered app.
pub const OP_EVENT_POST: u32 = 7;    // Publish bounded inline discussion/status hash event.
pub const OP_TASK_REPORT: u32 = 8;   // Report bounded task exit_code + artifact hash prefix.

// Explicitly marked UNIMPLEMENTED_IN_VOS operations (must NEVER return simulated OK).
pub const OP_VOICE_OPEN: u32 = 9;    // UNIMPLEMENTED_IN_VOS: no VOS native audio/mic driver yet.
pub const OP_FED_RELAY: u32 = 10;    // UNIMPLEMENTED_IN_VOS: V-Mail/Federation TLS returns E_NOSYS.
pub const OP_ADMIN_BIND: u32 = 11;   // UNIMPLEMENTED_IN_VOS: boot ABI lacks admin principal cap binding.

pub const CAP_HELLO: u64 = 1 << 0;
pub const CAP_STATUS: u64 = 1 << 1;
pub const CAP_APP_REGISTER: u64 = 1 << 2;
pub const CAP_INVITE_POLL: u64 = 1 << 3;
pub const CAP_EVENT_POST: u64 = 1 << 4;
pub const CAP_TASK_REPORT: u64 = 1 << 5;
// Bit 6..8 intentionally 0: voice, federation relay, and privileged stop are NOT available in VOS yet.
pub const CAPABILITIES: u64 =
    CAP_HELLO | CAP_STATUS | CAP_APP_REGISTER | CAP_INVITE_POLL | CAP_EVENT_POST | CAP_TASK_REPORT;

pub const OK: i32 = 0;
pub const UNSUPPORTED: i32 = -1; // matches libveltrix::E_NOSYS
pub const INVALID: i32 = -2;     // matches libveltrix::E_INVAL
pub const DENIED: i32 = -4;      // matches libveltrix::E_PERM
pub const FULL: i32 = -12;       // bounded table full

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Frame {
    pub id: u64,
    pub op: u32,
    pub arg0: u64,
    pub arg1: u64,
    pub arg2: u64,
}

pub fn encode_request(id: u64, op: u32, arg0: u64, arg1: u64, arg2: u64) -> [u8; SIZE] {
    let mut data = [0u8; SIZE];
    data[..4].copy_from_slice(b"VLNS");
    data[4..7].copy_from_slice(&VERSION);
    data[7] = 0; // request flag
    data[8..16].copy_from_slice(&id.to_le_bytes());
    data[16..20].copy_from_slice(&op.to_le_bytes());
    // bytes 20..24 status must be 0 in request
    data[24..32].copy_from_slice(&arg0.to_le_bytes());
    data[32..40].copy_from_slice(&arg1.to_le_bytes());
    data[40..48].copy_from_slice(&arg2.to_le_bytes());
    data
}

pub fn parse_request(data: &[u8]) -> Result<Frame, i32> {
    if data.len() != SIZE || data[..4] != *b"VLNS" || data[4..7] != VERSION {
        return Err(INVALID);
    }
    if data[7] != 0 || data[20..24] != [0, 0, 0, 0] {
        return Err(INVALID);
    }
    Ok(Frame {
        id: u64::from_le_bytes([data[8], data[9], data[10], data[11], data[12], data[13], data[14], data[15]]),
        op: u32::from_le_bytes([data[16], data[17], data[18], data[19]]),
        arg0: u64::from_le_bytes([data[24], data[25], data[26], data[27], data[28], data[29], data[30], data[31]]),
        arg1: u64::from_le_bytes([data[32], data[33], data[34], data[35], data[36], data[37], data[38], data[39]]),
        arg2: u64::from_le_bytes([data[40], data[41], data[42], data[43], data[44], data[45], data[46], data[47]]),
    })
}

pub fn encode_reply(req: Frame, status: i32, out0: u64, out1: u64, out2: u64) -> [u8; SIZE] {
    let mut data = [0u8; SIZE];
    data[..4].copy_from_slice(b"VLNS");
    data[4..7].copy_from_slice(&VERSION);
    data[7] = 1; // response flag; rejected if replayed as a request
    data[8..16].copy_from_slice(&req.id.to_le_bytes());
    data[16..20].copy_from_slice(&req.op.to_le_bytes());
    data[20..24].copy_from_slice(&status.to_le_bytes());
    data[24..32].copy_from_slice(&out0.to_le_bytes());
    data[32..40].copy_from_slice(&out1.to_le_bytes());
    data[40..48].copy_from_slice(&out2.to_le_bytes());
    data
}

pub fn parse_reply(data: &[u8]) -> Result<(Frame, i32), i32> {
    if data.len() != SIZE || data[..4] != *b"VLNS" || data[4..7] != VERSION || data[7] != 1 {
        return Err(INVALID);
    }
    let status = i32::from_le_bytes([data[20], data[21], data[22], data[23]]);
    let frame = Frame {
        id: u64::from_le_bytes([data[8], data[9], data[10], data[11], data[12], data[13], data[14], data[15]]),
        op: u32::from_le_bytes([data[16], data[17], data[18], data[19]]),
        arg0: u64::from_le_bytes([data[24], data[25], data[26], data[27], data[28], data[29], data[30], data[31]]),
        arg1: u64::from_le_bytes([data[32], data[33], data[34], data[35], data[36], data[37], data[38], data[39]]),
        arg2: u64::from_le_bytes([data[40], data[41], data[42], data[43], data[44], data[45], data[46], data[47]]),
    };
    Ok((frame, status))
}

/// Bounded in-memory EL0 registry state (zero heap allocation, fixed capacity).
pub const MAX_APPS: usize = 8;

#[derive(Clone, Copy)]
pub struct AppSlot {
    pub active: bool,
    pub owner_pid: u32,
    pub app_kind: u64,
    pub invite_room_id: u64,
    pub events_posted: u64,
    pub tasks_reported: u64,
}

impl AppSlot {
    pub const fn empty() -> Self {
        Self {
            active: false,
            owner_pid: 0,
            app_kind: 0,
            invite_room_id: 0,
            events_posted: 0,
            tasks_reported: 0,
        }
    }
}

pub struct ServiceState {
    pub apps: [AppSlot; MAX_APPS],
    pub handled: u64,
    pub event_seq: u64,
}

impl ServiceState {
    pub const fn new() -> Self {
        Self {
            apps: [AppSlot::empty(); MAX_APPS],
            handled: 0,
            event_seq: 0,
        }
    }

    fn find_by_pid(&mut self, pid: u32) -> Option<usize> {
        let mut i = 0;
        while i < MAX_APPS {
            if self.apps[i].active && self.apps[i].owner_pid == pid {
                return Some(i);
            }
            i += 1;
        }
        None
    }

    /// Dispatch a validated request using kernel-supplied `sender_pid` (never self-reported PID).
    pub fn handle(&mut self, req: Frame, sender_pid: u32, uptime_ms: u64) -> [u8; SIZE] {
        self.handled = self.handled.saturating_add(1);
        match req.op {
            OP_HELLO | OP_CAPS => encode_reply(req, OK, CAPABILITIES, 0, 0),
            OP_STATUS => {
                let mut active_apps = 0u64;
                let mut i = 0;
                while i < MAX_APPS {
                    if self.apps[i].active {
                        active_apps += 1;
                    }
                    i += 1;
                }
                encode_reply(req, OK, uptime_ms, self.handled, active_apps)
            }
            OP_STOP => encode_reply(req, DENIED, 0, 0, 0),
            OP_VOICE_OPEN | OP_FED_RELAY | OP_ADMIN_BIND => encode_reply(req, UNSUPPORTED, 0, 0, 0),
            OP_APP_REGISTER => {
                if sender_pid == 0 {
                    return encode_reply(req, DENIED, 0, 0, 0);
                }
                if let Some(idx) = self.find_by_pid(sender_pid) {
                    self.apps[idx].app_kind = req.arg0;
                    return encode_reply(req, OK, idx as u64, sender_pid as u64, 0);
                }
                let mut i = 0;
                while i < MAX_APPS {
                    if !self.apps[i].active {
                        self.apps[i] = AppSlot {
                            active: true,
                            owner_pid: sender_pid,
                            app_kind: req.arg0,
                            invite_room_id: 0,
                            events_posted: 0,
                            tasks_reported: 0,
                        };
                        return encode_reply(req, OK, i as u64, sender_pid as u64, 0);
                    }
                    i += 1;
                }
                encode_reply(req, FULL, 0, 0, 0)
            }
            OP_INVITE_POLL => match self.find_by_pid(sender_pid) {
                Some(idx) => encode_reply(req, OK, self.apps[idx].invite_room_id, self.event_seq, 0),
                None => encode_reply(req, DENIED, 0, 0, 0),
            },
            OP_EVENT_POST => match self.find_by_pid(sender_pid) {
                Some(idx) => {
                    self.event_seq = self.event_seq.saturating_add(1);
                    self.apps[idx].events_posted = self.apps[idx].events_posted.saturating_add(1);
                    encode_reply(req, OK, self.event_seq, self.apps[idx].events_posted, req.arg0)
                }
                None => encode_reply(req, DENIED, 0, 0, 0),
            },
            OP_TASK_REPORT => match self.find_by_pid(sender_pid) {
                Some(idx) => {
                    self.apps[idx].tasks_reported = self.apps[idx].tasks_reported.saturating_add(1);
                    encode_reply(req, OK, req.arg0, req.arg1, self.apps[idx].tasks_reported)
                }
                None => encode_reply(req, DENIED, 0, 0, 0),
            },
            _ => encode_reply(req, UNSUPPORTED, 0, 0, 0),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_and_replay_rejection() {
        let req_bytes = encode_request(42, OP_APP_REGISTER, 0xA11CE, 0, 0);
        let parsed = parse_request(&req_bytes).expect("valid request");
        assert_eq!(parsed.id, 42);
        assert_eq!(parsed.op, OP_APP_REGISTER);
        let rep = encode_reply(parsed, OK, 0, 7, 0);
        // Reply cannot be replayed as request.
        assert_eq!(parse_request(&rep), Err(INVALID));
        let (rep_frame, status) = parse_reply(&rep).expect("valid reply");
        assert_eq!(status, OK);
        assert_eq!(rep_frame.arg1, 7);
    }

    #[test]
    fn unimplemented_vos_interfaces_fail_closed() {
        let mut st = ServiceState::new();
        for op in [OP_VOICE_OPEN, OP_FED_RELAY, OP_ADMIN_BIND] {
            let req = parse_request(&encode_request(1, op, 0, 0, 0)).unwrap();
            let (_, status) = parse_reply(&st.handle(req, 10, 100)).unwrap();
            assert_eq!(status, UNSUPPORTED);
        }
        let stop_req = parse_request(&encode_request(2, OP_STOP, 0, 0, 0)).unwrap();
        let (_, stop_status) = parse_reply(&st.handle(stop_req, 10, 100)).unwrap();
        assert_eq!(stop_status, DENIED);
    }

    #[test]
    fn unregistered_pid_cannot_post_or_report() {
        let mut st = ServiceState::new();
        let post = parse_request(&encode_request(3, OP_EVENT_POST, 99, 0, 0)).unwrap();
        assert_eq!(parse_reply(&st.handle(post, 55, 10)).unwrap().1, DENIED);

        let reg = parse_request(&encode_request(4, OP_APP_REGISTER, 1, 0, 0)).unwrap();
        assert_eq!(parse_reply(&st.handle(reg, 55, 11)).unwrap().1, OK);

        let post2 = parse_request(&encode_request(5, OP_EVENT_POST, 99, 0, 0)).unwrap();
        let (rf, status) = parse_reply(&st.handle(post2, 55, 12)).unwrap();
        assert_eq!(status, OK);
        assert_eq!(rf.arg0, 1);

        let report = parse_request(&encode_request(6, OP_TASK_REPORT, 777, 0, 0)).unwrap();
        let (rf2, status2) = parse_reply(&st.handle(report, 55, 13)).unwrap();
        assert_eq!(status2, OK);
        assert_eq!(rf2.arg2, 1);
    }
}
