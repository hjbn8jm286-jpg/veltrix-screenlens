#![no_std]
#![no_main]

//! Run only inside VOS after installing the service; host metadata checks don't run it.
use libveltrix as ux;
use vlens_vos_protocol as protocol;

#[no_mangle]
#[link_section = ".text._start"]
pub extern "C" fn _start(_arg0: u64, _arg1: u64) -> ! {
    let Some(endpoint) = ux::wait_for_service("veltrix.vlens", 2000) else { ux::exit(1); };
    for (id, op) in [(1, protocol::HELLO), (2, protocol::CAPS),
                     (3, protocol::STATUS), (4, protocol::STOP)] {
        let request = ux::IpcMsg::from_bytes(protocol::TAG, &protocol::request(id, op));
        let mut response = ux::IpcMsg::empty();
        if ux::ipc_call(endpoint, &request, &mut response) != ux::E_OK
            || response.tag != protocol::TAG || response.len != 48
            || response.data[..7] != request.data[..7] || response.data[7] != 1
            || response.data[8..20] != request.data[8..20]
        { ux::exit(2); }
        let status = i32::from_le_bytes([response.data[20], response.data[21],
                                        response.data[22], response.data[23]]);
        let expected = if op == protocol::STOP { protocol::DENIED } else { protocol::OK };
        if status != expected { ux::exit(3); }
        if op == protocol::CAPS && response.data[24..32] != protocol::CAPABILITIES.to_le_bytes()
        { ux::exit(4); }
    }
    let _ = ux::cap_close(endpoint);
    ux::print("[vlens-probe] PASS hello/caps/status/unauthorized-stop-denied\n");
    ux::exit(0)
}
