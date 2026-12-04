import Foundation
import Darwin

enum LocalNetworkAddresses {
    static func ipv4() -> [String] {
        var head: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&head) == 0 else { return [] }
        defer { freeifaddrs(head) }
        var result: [String] = []
        var cursor=head
        while let current=cursor {
            defer { cursor=current.pointee.ifa_next }
            guard let address=current.pointee.ifa_addr,address.pointee.sa_family==UInt8(AF_INET),current.pointee.ifa_flags & UInt32(IFF_UP) != 0,current.pointee.ifa_flags & UInt32(IFF_LOOPBACK) == 0 else { continue }
            var buffer=[CChar](repeating:0,count:Int(NI_MAXHOST))
            let code=getnameinfo(address,socklen_t(address.pointee.sa_len),&buffer,socklen_t(buffer.count),nil,0,NI_NUMERICHOST)
            if code==0 { result.append(String(cString:current.pointee.ifa_name)+": "+String(cString:buffer)) }
        }
        return result.sorted()
    }
}
