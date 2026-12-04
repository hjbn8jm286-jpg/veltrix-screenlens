import SwiftUI

struct NearbyPanel: View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var link: NearbyLink
    var body: some View {
        let _ = interfaceLocale
        
        HStack {
            Button("发现 Apple 设备") { link.start() }
            Menu(L("选择 Apple 设备（\(link.peers.count)）")) {
                ForEach(link.peers, id: \.self) { peer in Button(peer.displayName) { link.connect(peer) } }
                if link.peers.isEmpty { Text("请在另一台设备开启附近设备") }
            }
            Button("断开") { link.stop() }
            Text(L(link.status)).font(.caption).foregroundStyle(.secondary)
        }.alert("允许附近设备连接？", isPresented: Binding(get: { link.invitation != nil }, set: { if !$0 { link.answer(false) } })) {
            Button("允许") { link.answer(true) }; Button("拒绝", role: .cancel) { link.answer(false) }
        } message: { Text(link.invitation ?? "") }
    }
}
