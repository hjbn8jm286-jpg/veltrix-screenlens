#![no_std]

//! V-Lens Forge 0.0.4 VOS `no_std` Client SDK (`vlens-forge-sdk/0.0.4`).
//!
//! Allows any VOS EL0 application to call `veltrix.vlens.entity` for:
//! - Forge capability discovery (`OP_FORGE_CAPS`)
//! - Autonomous team spawning with kernel-enforced depth caps (`OP_FORGE_TEAM_SPAWN`)
//! - Verified plugin registration (`OP_FORGE_PLUGIN_REGISTER`)
//! - Task evidence submission (`OP_FORGE_TASK_SUBMIT`)
//! - Token budget reservation (`OP_FORGE_BUDGET_CHECK`)

use crate::protocol as proto;

pub trait IpcTransport {
    fn call(&mut self, tag: u64, req: &[u8; proto::SIZE]) -> Result<[u8; proto::SIZE], i32>;
}

pub struct ForgeVosClient<T: IpcTransport> {
    transport: T,
    next_id: u64,
}

impl<T: IpcTransport> ForgeVosClient<T> {
    pub fn new(transport: T) -> Self {
        Self { transport, next_id: 1 }
    }

    fn send(&mut self, op: u32, a0: u64, a1: u64, a2: u64) -> Result<proto::Frame, i32> {
        let id = self.next_id;
        self.next_id = self.next_id.wrapping_add(1);
        let bytes = proto::encode_request(id, op, a0, a1, a2);
        let rep = self.transport.call(proto::TAG, &bytes)?;
        let (frame, status) = proto::parse_reply(&rep)?;
        if frame.id != id || frame.op != op {
            return Err(proto::INVALID);
        }
        if status != proto::OK {
            return Err(status);
        }
        Ok(frame)
    }

    pub fn register_entity(&mut self, entity_hash: u64) -> Result<(u64, u64), i32> {
        let f = self.send(proto::OP_ENTITY_REGISTER, entity_hash, 0, 0)?;
        Ok((f.arg0, f.arg1))
    }

    pub fn forge_caps(&mut self) -> Result<(u64, u64, u64), i32> {
        let f = self.send(proto::OP_FORGE_CAPS, 0, 0, 0)?;
        Ok((f.arg0, f.arg1, f.arg2))
    }

    pub fn spawn_team(&mut self, role_mask: u64, depth: u64, team_hash: u64) -> Result<(u64, u64), i32> {
        let f = self.send(proto::OP_FORGE_TEAM_SPAWN, role_mask, depth, team_hash)?;
        Ok((f.arg0, f.arg1))
    }

    pub fn register_verified_plugin(&mut self, plugin_hash: u64, version_packed: u64) -> Result<u64, i32> {
        let f = self.send(proto::OP_FORGE_PLUGIN_REGISTER, plugin_hash, version_packed, 1)?;
        Ok(f.arg0)
    }

    pub fn submit_task_artifact(&mut self, task_hash: u64, artifact_hash: u64, exit_code: u64) -> Result<u64, i32> {
        let f = self.send(proto::OP_FORGE_TASK_SUBMIT, task_hash, artifact_hash, exit_code)?;
        Ok(f.arg0)
    }

    pub fn reserve_budget(&mut self, req_tokens: u64, req_slots: u64) -> Result<(u64, u64), i32> {
        let f = self.send(proto::OP_FORGE_BUDGET_CHECK, req_tokens, req_slots, 0)?;
        Ok((f.arg0, f.arg1))
    }
}
