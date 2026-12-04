#![no_std]

//! Versioned V-Lens VOS EL0 Client SDK (`vlens-sdk/0.0.2`).
//!
//! Allows any VOS EL0 application to connect to `veltrix.vlens` over standard
//! VOS IPC (`libveltrix::svc_lookup` + `ipc_call`), register its meeting identity
//! bound to kernel-verified `sender_pid`, poll invitations, post bounded events,
//! and report task completion hashes.

use libveltrix as ux;
use vlens_vos_dialogue_protocol as proto;

pub struct VLensClient {
    endpoint: u32,
    next_req_id: u64,
}

impl VLensClient {
    pub fn connect() -> Result<Self, i64> {
        let ep = ux::svc_lookup("veltrix.vlens");
        if ep < 0 {
            return Err(ep);
        }
        Ok(Self { endpoint: ep as u32, next_req_id: 1 })
    }

    fn call(&mut self, op: u32, arg0: u64, arg1: u64, arg2: u64) -> Result<(proto::Frame, i32), i64> {
        let id = self.next_req_id;
        self.next_req_id = self.next_req_id.saturating_add(1);
        let bytes = proto::encode_request(id, op, arg0, arg1, arg2);
        let req = ux::IpcMsg::from_bytes(proto::TAG, &bytes);
        let mut rep = ux::IpcMsg::empty();
        let rc = ux::ipc_call(self.endpoint, &req, &mut rep);
        if rc < 0 {
            return Err(rc);
        }
        if rep.tag != proto::TAG || rep.len != proto::SIZE as u32 {
            return Err(ux::E_INVAL);
        }
        match proto::parse_reply(&rep.data) {
            Ok((frame, status)) if frame.id == id && frame.op == op => Ok((frame, status)),
            _ => Err(ux::E_INVAL),
        }
    }

    pub fn capabilities(&mut self) -> Result<u64, i64> {
        let (frame, st) = self.call(proto::OP_CAPS, 0, 0, 0)?;
        if st != proto::OK { return Err(st as i64); }
        Ok(frame.arg0)
    }

    pub fn register_app(&mut self, app_kind: u64) -> Result<(u64, u64), i64> {
        let (frame, st) = self.call(proto::OP_APP_REGISTER, app_kind, 0, 0)?;
        if st != proto::OK { return Err(st as i64); }
        Ok((frame.arg0, frame.arg1))
    }

    pub fn poll_invite(&mut self) -> Result<(u64, u64), i64> {
        let (frame, st) = self.call(proto::OP_INVITE_POLL, 0, 0, 0)?;
        if st != proto::OK { return Err(st as i64); }
        Ok((frame.arg0, frame.arg1))
    }

    pub fn post_event(&mut self, topic_hash: u64, body_hash: u64) -> Result<u64, i64> {
        let (frame, st) = self.call(proto::OP_EVENT_POST, topic_hash, body_hash, 0)?;
        if st != proto::OK { return Err(st as i64); }
        Ok(frame.arg0)
    }

    pub fn report_task(&mut self, task_id: u64, exit_code: u64, artifact_hash_prefix: u64) -> Result<u64, i64> {
        let (frame, st) = self.call(proto::OP_TASK_REPORT, task_id, exit_code, artifact_hash_prefix)?;
        if st != proto::OK { return Err(st as i64); }
        Ok(frame.arg2)
    }
}
