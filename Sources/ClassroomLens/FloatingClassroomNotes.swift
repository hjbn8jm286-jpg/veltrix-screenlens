import SwiftUI

struct FloatingClassroomNotes:View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var notebook:Notebook
    @State private var draft=""
    @State private var collapsed=false
    @AppStorage("classroom.floatingNotesDocked") private var docked=false
    @State private var offset=CGSize.zero
    @GestureState private var dragTranslation=CGSize.zero
    var body:some View {
        let _ = interfaceLocale
        
        if docked {
            Button { docked=false } label: { Image(systemName:"note.text").frame(width:30,height:44) }
                .buttonStyle(.plain).background(.regularMaterial,in:RoundedRectangle(cornerRadius:8)).help("展开课堂笔记").accessibilityLabel("展开课堂笔记")
        } else {
        VStack(alignment:.leading,spacing:10){
            HStack(spacing:8){
                HStack {
                    Image(systemName:"note.text")
                    Text("悬浮课堂笔记").font(.headline)
                    Spacer(minLength:0)
                    Image(systemName:"arrow.up.and.down.and.arrow.left.and.right").foregroundStyle(.secondary)
                }
                .frame(maxWidth:.infinity,minHeight:32)
                .contentShape(Rectangle())
                .help("按住标题栏即可拖动")
                .highPriorityGesture(DragGesture(minimumDistance:1,coordinateSpace:.global)
                    .updating($dragTranslation){value,state,_ in state=value.translation}
                    .onEnded{value in offset.width += value.translation.width;offset.height += value.translation.height})
                Button { docked=true;offset = .zero } label: { Image(systemName:"sidebar.right").frame(width:26,height:32) }
                    .buttonStyle(.plain).help("收起到侧边").accessibilityLabel("收起到侧边")
                Button{collapsed.toggle()}label:{Image(systemName:collapsed ? "chevron.down":"chevron.up").frame(width:26,height:32)}
                    .buttonStyle(.plain).help(collapsed ? L("展开课堂笔记"):L("折叠课堂笔记"))
            }

            if !collapsed {
            ScrollViewReader{proxy in ScrollView{Text(notebook.text.isEmpty ? L("正式笔记将在这里显示"):notebook.text).textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading);Color.clear.frame(height:1).id("end")}.frame(height:210).onChange(of:notebook.text){_,_ in proxy.scrollTo("end",anchor:.bottom)}}
            Divider()
            TextField("写一句，回车加入正式笔记",text:$draft).textFieldStyle(.roundedBorder).onSubmit{let value=draft.trimmingCharacters(in:.whitespacesAndNewlines);guard !value.isEmpty else{return};notebook.append(value);draft=""}
            Text("回车提交并清空输入 · 拖动标题移动 · Esc退出全屏").font(.caption2).foregroundStyle(.secondary)
            }
        }.padding(14).frame(width:320).background(.ultraThinMaterial,in:RoundedRectangle(cornerRadius:16)).overlay(RoundedRectangle(cornerRadius:16).stroke(.white.opacity(0.2))).shadow(radius:16).offset(x:offset.width+dragTranslation.width,y:offset.height+dragTranslation.height).transaction{$0.animation=nil}
        }
    }
}
