#![no_std]
#![no_main]

//! Real VOS EL0 service adapter source. Not linked or boot-accepted by host checks.
use libveltrix as ux;
use vlens_vos_protocol as protocol;

const _: () = assert!(protocol::INVALID as i64 == ux::E_INVAL);
const _: () = assert!(protocol::DENIED as i64 == ux::E_PERM);
const _: () = assert!(protocol::UNSUPPORTED as i64 == ux::E_NOSYS);

#[no_mangle]
#[link_section = ".text._start"]
pub extern "C" fn _start(_arg0: u64, _arg1: u64) -> ! {
    let ep = ux::ep_create();
    if ep < 0 { ux::exit(-1); }
    let endpoint = ep as u32;
    if ux::svc_register("veltrix.vlens", endpoint) != ux::E_OK {
        let _ = ux::cap_close(endpoint);
        ux::exit(-2);
    }
    let mut handled = 0u64;
    loop {
        let mut req = ux::IpcMsg::empty();
        let result = ux::ipc_recv(endpoint, &mut req);
        if result < 0 {
            let _ = ux::cap_close(endpoint);
            ux::exit(-3);
        }
        // ipc_send has no reply capability. Never execute one-way requests.
        if result == 0 {
            if req.cap != ux::CAP_NONE { let _ = ux::cap_close(req.cap); }
            continue;
        }
        let reply_cap = result as u32;
        let valid_header = req.tag == protocol::TAG && req.len == protocol::SIZE as u32;
        let has_transferred_cap = req.cap != ux::CAP_NONE;
        // This read-only version accepts no transferred capabilities or SHM.
        if has_transferred_cap { let _ = ux::cap_close(req.cap); }
        let parsed = if valid_header && !has_transferred_cap {
            protocol::parse(&req.data)
        } else { Err(protocol::INVALID) };
        let output = match parsed {
            Ok(request) => {
                handled = handled.saturating_add(1);
                ux::IpcMsg::from_bytes(protocol::TAG,
                    &protocol::reply(request, ux::uptime_ms(), handled))
            }
            Err(_) => ux::IpcMsg::from_bytes(ux::E_INVAL as u64, &[]),
        };
        // Kernel consumes the one-shot reply capability in ipc_reply.
        let _ = ux::ipc_reply(reply_cap, &output);
    }
}
