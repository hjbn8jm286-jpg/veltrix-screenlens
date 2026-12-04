#![no_std]

//! V-Lens Genesis 0.0.1 service-private inline IPC, independent of kernel opcodes.
//! No Agent, model, room or execution is simulated by this status-only adapter.

pub const TAG: u64 = 0x564c_454e_5300_0001;
pub const SIZE: usize = 48;
pub const VERSION: [u8; 3] = [0, 0, 1];
pub const HELLO: u32 = 1;
pub const CAPS: u32 = 2;
pub const STATUS: u32 = 3;
pub const STOP: u32 = 4;
pub const CAP_HELLO: u64 = 1;
pub const CAP_STATUS: u64 = 2;
pub const CAP_QUERY: u64 = 4;
pub const CAPABILITIES: u64 = CAP_HELLO | CAP_STATUS | CAP_QUERY;
pub const OK: i32 = 0;
pub const INVALID: i32 = -2;
pub const UNSUPPORTED: i32 = -1;
pub const DENIED: i32 = -4;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Request {
    pub id: u64,
    pub op: u32,
}

pub fn request(id: u64, op: u32) -> [u8; SIZE] {
    let mut data = [0; SIZE];
    data[..4].copy_from_slice(b"VLNS");
    data[4..7].copy_from_slice(&VERSION);
    data[8..16].copy_from_slice(&id.to_le_bytes());
    data[16..20].copy_from_slice(&op.to_le_bytes());
    data
}

pub fn parse(data: &[u8]) -> Result<Request, i32> {
    if data.len() != SIZE || data[..4] != *b"VLNS" || data[4..7] != VERSION {
        return Err(INVALID);
    }
    // Requests have no flags, status or payload in this version. Reject extensions.
    if data[7] != 0 || data[20..].iter().any(|b| *b != 0) {
        return Err(INVALID);
    }
    let mut id = [0; 8];
    let mut op = [0; 4];
    id.copy_from_slice(&data[8..16]);
    op.copy_from_slice(&data[16..20]);
    Ok(Request { id: u64::from_le_bytes(id), op: u32::from_le_bytes(op) })
}

pub fn reply(req: Request, uptime_ms: u64, handled: u64) -> [u8; SIZE] {
    let mut data = request(req.id, req.op);
    data[7] = 1; // Response; cannot be replayed as a request.
    let status = match req.op {
        HELLO | CAPS => {
            data[24..32].copy_from_slice(&CAPABILITIES.to_le_bytes());
            OK
        }
        STATUS => {
            data[24..32].copy_from_slice(&uptime_ms.to_le_bytes());
            data[32..40].copy_from_slice(&handled.to_le_bytes());
            // Last eight bytes reserved; no claimed Agent/session count.
            OK
        }
        // There is no authenticated controller binding in the existing boot ABI.
        // The actual emergency stop is the existing supervisor proc_kill capability.
        STOP => DENIED,
        _ => UNSUPPORTED,
    };
    data[20..24].copy_from_slice(&status.to_le_bytes());
    data
}

#[cfg(test)]
mod tests {
    use super::*;

    fn status(data: &[u8; SIZE]) -> i32 {
        i32::from_le_bytes([data[20], data[21], data[22], data[23]])
    }

    #[test]
    fn request_roundtrip_and_exact_size() {
        let req = request(u64::MAX, STATUS);
        assert_eq!(req.len(), 48);
        assert_eq!(parse(&req), Ok(Request { id: u64::MAX, op: STATUS }));
        for len in 0..SIZE { assert_eq!(parse(&req[..len]), Err(INVALID)); }
        assert_eq!(parse(&[0u8; 49]), Err(INVALID));
    }

    #[test]
    fn version_flags_payload_and_response_rejected() {
        for index in [0, 4, 5, 6, 7, 20, 24, 47] {
            let mut req = request(1, HELLO);
            req[index] ^= 0xff;
            assert_eq!(parse(&req), Err(INVALID));
        }
        assert_eq!(parse(&reply(Request { id: 1, op: HELLO }, 0, 0)), Err(INVALID));
    }

    #[test]
    fn status_reports_only_measured_values() {
        let response = reply(Request { id: 7, op: STATUS }, 123, 8);
        assert_eq!(status(&response), OK);
        assert_eq!(&response[24..32], &123u64.to_le_bytes());
        assert_eq!(&response[32..40], &8u64.to_le_bytes());
        assert_eq!(&response[40..], &[0u8; 8]);
    }

    #[test]
    fn capabilities_do_not_advertise_execution_or_stop() {
        for op in [HELLO, CAPS] {
            let response = reply(Request { id: 1, op }, 0, 0);
            assert_eq!(status(&response), OK);
            assert_eq!(&response[24..32], &7u64.to_le_bytes());
        }
    }

    #[test]
    fn stop_fails_closed_and_unknown_operation_is_unsupported() {
        assert_eq!(status(&reply(Request { id: 1, op: STOP }, 0, 0)), DENIED);
        assert_eq!(status(&reply(Request { id: 2, op: 99 }, 0, 0)), UNSUPPORTED);
    }
}
