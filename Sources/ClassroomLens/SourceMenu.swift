import SwiftUI
import MultipeerConnectivity

struct SourceMenu: View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var camera: Camera
    @ObservedObject var link: NearbyLink
    @State private var showIPadHelp = false
    @State private var showAndroid = false
    private var wireless: [MCPeerID] {
        var result = link.connected
        for peer in link.peers where !result.contains(peer) { result.append(peer) }
        return result
    }
    var body: some View {
        let _ = interfaceLocale
        
        Menu {
            Section("本机 / USB / 连续互通相机") {
                ForEach(camera.devices, id: \.uniqueID) { device in
                    Button {
                        guard camera.maySelectDevice(device.uniqueID) else { return }
                        camera.remoteKind = ""; camera.remoteSource = false
                        link.stop(); link.start(); camera.android.stop(); camera.frozen = false
                        camera.selectDevice(device.uniqueID)
                    } label: {
                        Label(device.localizedName, systemImage: !camera.remoteSource && camera.selectedDevice == device.uniqueID ? "checkmark" : "video")
                    }
                }
                if camera.devices.isEmpty { Text("没有系统可用摄像头") }
            }
            Button { link.start(); showIPadHelp = true } label: { Label("iPad 相机…",systemImage:"ipad") }
            AndroidSourceEntries(receiver:camera.android) { showAndroid = true }
            Section("iPhone / 其他附近无线设备") {
                ForEach(wireless.filter { !$0.displayName.hasPrefix("iPad") }, id: \.self) { peer in
                    Button {
                        camera.frozen = false
                        if !link.connected.contains(peer) { link.connect(peer) } else { link.requestCamera() }
                    } label: {
                        Label(peer.displayName + (link.connected.contains(peer) ? (camera.remoteSource ? L(" · 正在接收") : L(" · 已连接，等待共享画面")) : L(" · 可连接")), systemImage: link.connected.contains(peer) && camera.remoteSource ? "checkmark" : "wifi")
                    }
                }
                if wireless.isEmpty { Text("尚未发现：请在 iPhone / iPad 打开配套应用并允许本地网络") }
            }
            Divider()
            Button("刷新并发现设备") { camera.refreshDevices(); link.start() }
        } label: {
            Label(L("画面来源：") + (camera.remoteSource ? camera.remoteName : camera.devices.first(where: { $0.uniqueID == camera.selectedDevice })?.localizedName ?? L("等待设备")), systemImage: camera.remoteSource ? "wifi" : "video")
        }
        .id(interfaceLocale.identifier)
        .sheet(isPresented:$showAndroid) {
            VStack(alignment:.leading,spacing:16) {
                Text("Android / vivo 相机").font(.title2)
                AndroidControls(receiver:camera.android)
                Button("使用已连接安卓画面") { link.stop(); camera.remoteKind = "android"; camera.frozen = false; showAndroid = false }.disabled(!camera.android.connected)
                Button("完成") { showAndroid = false }
            }.padding(24).frame(width:600)
        }
        .sheet(isPresented:$showIPadHelp) {
            VStack(alignment:.leading,spacing:16) {
                Text("选择 iPad 相机").font(.title2)
                let iPads = wireless.filter { $0.displayName.hasPrefix("iPad") }
                if iPads.isEmpty { Text("尚未发现 iPad。请在 iPad 打开课堂扩屏，允许本地网络访问，并保持应用在前台。") }
                ForEach(iPads,id: \.self) { peer in
                    Button {
                        camera.frozen = false
                        if link.connected.contains(peer) { link.requestCamera() } else { link.connect(peer) }
                    } label: { Label(peer.displayName + (link.connected.contains(peer) ? L(" · 请求开始共享") : L(" · 连接")), systemImage:"ipad") }
                }
                Text(L(link.status)).foregroundStyle(.secondary)
                Text("点击后请在 iPad 确认连接及相机共享。仅插 USB-C 不会自动成为摄像头。").font(.caption)
                HStack { Button("刷新发现") { link.stop(); link.start() }; Spacer(); Button("完成") { showIPadHelp = false } }
            }.padding(24).frame(width:520)
        }
        .help("系统摄像头与无线 iPhone/iPad 使用统一来源入口；无线发射端需开启共享")
    }
}

struct AndroidSourceEntries: View {
    @ObservedObject var receiver: AndroidReceiver
    var showSettings: () -> Void
    var body: some View {
        Section("Android / vivo 摄像头") {
            ForEach(receiver.nearbyCameras) { peer in
                Button { receiver.requestCamera(peer) } label: { Label(peer.name,systemImage:"smartphone") }
            }
            if receiver.nearbyCameras.isEmpty { Text("未发现安卓：请保持新版配套端在前台并连接同一Wi-Fi") }
            Button("安卓连接设置与配对…",action:showSettings)
        }
    }
}
