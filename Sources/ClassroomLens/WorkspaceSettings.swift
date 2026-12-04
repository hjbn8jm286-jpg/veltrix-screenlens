import MedCoreCore
import SwiftUI
import AVFoundation
import AppKit

struct WorkspaceSettings:View {
    @ObservedObject var camera:Camera
    var showAI:()->Void = {}
    @AppStorage("classroom.language") private var language="zh-Hans"
    @AppStorage("classroom.defaultDisplay") private var defaultDisplay="填满裁切"
    @AppStorage("classroom.defaultLiveText") private var defaultLiveText=true
    @AppStorage("classroom.ocrLanguage") private var ocrLanguage="中英混合"
    @AppStorage("classroom.ocrCopyByDefault") private var copyOCR=false
    @AppStorage("classroom.importPreview") private var importPreview=true
    @AppStorage("classroom.scrollSensitivity") private var scrollSensitivity=1.6
    @State private var status=""
    private func permission(_ media:AVMediaType)->String {
        switch AVCaptureDevice.authorizationStatus(for:media){case .authorized:return "已允许";case .denied:return "未允许";case .restricted:return "受系统限制";case .notDetermined:return "尚未请求";@unknown default:return "未知"}
    }
    private func showNotes(){
        let folder=FileManager.default.urls(for:.applicationSupportDirectory,in:.userDomainMask)[0].appendingPathComponent("ClassroomLens")
        let file=folder.appendingPathComponent("ClassroomNotes.txt")
        if FileManager.default.fileExists(atPath:file.path){NSWorkspace.shared.activateFileViewerSelecting([file])}else{NSWorkspace.shared.open(folder)}
    }
    private func diagnostics(){
        let panel=NSSavePanel();panel.allowedContentTypes=[.json];panel.nameFieldStringValue="课堂扩屏诊断.json"
        guard panel.runModal() == .OK,let url=panel.url else{return}
        let values:[String:Any]=["appVersion":Bundle.main.object(forInfoDictionaryKey:"CFBundleShortVersionString") as? String ?? "development","system":ProcessInfo.processInfo.operatingSystemVersionString,"slot":camera.slot,"capture":camera.resolution,"cameraPermission":permission(.video),"microphonePermission":permission(.audio),"remoteInput":camera.remoteSource,"connectedApplePeers":camera.link.connected.count,"directConnection":camera.android.connected,"ocrLanguage":ocrLanguage]
        do{try JSONSerialization.data(withJSONObject:values,options:[.prettyPrinted,.sortedKeys]).write(to:url,options:.atomic);status="诊断已保存；不含画面、笔记正文、配对码或证书私钥"}catch{status=error.localizedDescription}
    }
    var body:some View {
        Form {
            EditorSizeSetting()
            Section("语言") {
                Picker("界面语言",selection:$language){Text(verbatim:"简体中文").tag("zh-Hans");Text(verbatim:"正體中文").tag("zh-Hant");Text(verbatim:"English").tag("en")}
                Text("切换即时生效，笔记和识别原文保持不变。").font(.caption).foregroundStyle(.secondary)
            }
            Section("启动与显示") {
                HStack{Text("滚动灵敏度");Slider(value:$scrollSensitivity,in:1...3,step:0.1);Text(String(format:"%.1f×",scrollSensitivity)).monospacedDigit()}
                Picker("默认显示方式",selection:$defaultDisplay){ForEach(["自适应","填满裁切","拉伸铺满"],id:\.self){Text(LocalizedStringKey($0))}}
                Toggle("默认开启画面文字选择",isOn:$defaultLiveText)
                Text("启动偏好在下次打开应用时生效；当前两路可分别调整。").font(.caption).foregroundStyle(.secondary)
            }
            Section("文字识别") {
                Picker("识别语言",selection:$ocrLanguage){ForEach(["中英混合","中文","英文"],id:\.self){Text(LocalizedStringKey($0))}}
                Toggle("提取文字后同时复制",isOn:$copyOCR)
                Text("识别在本机完成。选择中的实况文本保留到取消选区，避免动态画面打断复制。").font(.caption).foregroundStyle(.secondary)
            }
            Section("导入与导出") {
                Toggle("导入前预览和编辑",isOn:$importPreview)
                Text("Word、PDF、Excel、PowerPoint、Markdown、HTML、ODT、iWork和常见文本/图片。表格与文档以可编辑文字导入，不能完整保留版式。").font(.caption).foregroundStyle(.secondary)
            }
            Section("权限与数据") {
                LabeledContent("摄像头",value:L(permission(.video)))
                LabeledContent("麦克风",value:L(permission(.audio)))
                Button("打开系统设置"){if let app=NSWorkspace.shared.urlForApplication(withBundleIdentifier:"com.apple.systempreferences"){NSWorkspace.shared.openApplication(at:app,configuration:.init())}}
                Button("在访达中显示课堂笔记",action:showNotes)
                Button("导出精简诊断…",action:diagnostics)
                Text(L("画面\(camera.slot) · 通用接收端口 \(camera.android.listeningPort)")).font(.caption).foregroundStyle(.secondary)
            }
            Section("自定义快捷键"){ShortcutSettings()}
            Section("AI与费用保护") {
                AIModelPicker()
                Button("AI连接与校对…",action:showAI)
                Text("讲解缓存10分钟，仅保留在本机内存；新请求间隔3秒，同一请求合并；遇到429暂停至少10秒，不自动重试。").font(.caption).foregroundStyle(.secondary)
            }
            Section("关于") {
                LabeledContent("课堂扩屏",value:Bundle.main.object(forInfoDictionaryKey:"CFBundleShortVersionString") as? String ?? "开发版")
                Button("恢复启动与识别默认值"){defaultDisplay="填满裁切";defaultLiveText=true;ocrLanguage="中英混合";copyOCR=false;status="已恢复偏好，笔记和收藏未改动"}
                if !status.isEmpty{Text(L(status)).font(.caption).textSelection(.enabled)}
            }
        }.formStyle(.grouped)
    }
}
