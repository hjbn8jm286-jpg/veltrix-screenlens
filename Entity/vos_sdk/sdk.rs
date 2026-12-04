#![no_std]

//! V-Lens Entity VOS EL0 Client SDK (`vlens-entity-sdk/0.0.3`).
//!
//! Third-party VOS apps register as Entity principals, spawn agents (hash report),
//! probe plugins, delegate/report tasks, and post bounded events over standard VOS IPC.
//! Native-dev / Federation / voice remain UNIMPLEMENTED_IN_VOS.

use libveltrix as ux;
use vlens_vos_entity_protocol as proto;

pub struct EntityClient {
    endpoint: u32,
    next_req_id: u64,
}

impl EntityClient {
    pub fn connect() -> Result<Self, i64> {
        let ep = ux::svc_lookup("veltrix.vlens.entity");
        if ep < 0 {
            return Err(ep);
        }
        Ok(Self {
            endpoint: ep as u32,
            next_req_id: 1,
        })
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
        if st != proto::OK {
            return Err(st as i64);
        }
        Ok(frame.arg0)
    }

    pub fn register_entity(&mut self, entity_hash: u64) -> Result<(u64, u64), i64> {
        let (frame, st) = self.call(proto::OP_ENTITY_REGISTER, entity_hash, 0, 0)?;
        if st != proto::OK {
            return Err(st as i64);
        }
        Ok((frame.arg0, frame.arg1))
    }

    pub fn spawn_agent(&mut self, role_hash: u64, adapter_hash: u64) -> Result<u64, i64> {
        let (frame, st) = self.call(proto::OP_AGENT_SPAWN, role_hash, adapter_hash, 0)?;
        if st != proto::OK {
            return Err(st as i64);
        }
        Ok(frame.arg0)
    }

    pub fn probe_plugin(&mut self, plugin_kind_hash: u64) -> Result<u64, i64> {
        let (frame, st) = self.call(proto::OP_PLUGIN_PROBE, plugin_kind_hash, 0, 0)?;
        if st != proto::OK {
            return Err(st as i64);
        }
        Ok(frame.arg1)
    }

    pub fn delegate_task(&mut self, to_entity_hash: u64, objective_hash: u64) -> Result<u64, i64> {
        let (frame, st) = self.call(proto::OP_TASK_DELEGATE, to_entity_hash, objective_hash, 0)?;
        if st != proto::OK {
            return Err(st as i64);
        }
        Ok(frame.arg2)
    }

    pub fn report_task(&mut self, task_id: u64, exit_code: u64, artifact_prefix: u64) -> Result<(), i64> {
        let (_frame, st) = self.call(proto::OP_TASK_REPORT, task_id, exit_code, artifact_prefix)?;
        if st != proto::OK {
            return Err(st as i64);
        }
        Ok(())
    }

    pub fn post_event(&mut self, topic_hash: u64, body_hash: u64) -> Result<u64, i64> {
        let (frame, st) = self.call(proto::OP_EVENT_POST, topic_hash, body_hash, 0)?;
        if st != proto::OK {
            return Err(st as i64);
        }
        Ok(frame.arg0)
    }
}
