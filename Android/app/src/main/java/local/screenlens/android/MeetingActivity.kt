package local.screenlens.android

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.SystemClock
import android.view.View
import android.widget.*
import io.livekit.android.LiveKit
import io.livekit.android.RoomOptions
import io.livekit.android.renderer.TextureViewRenderer
import io.livekit.android.room.Room
import io.livekit.android.room.track.RemoteAudioTrack
import io.livekit.android.room.track.VideoTrack
import kotlinx.coroutines.*
import okhttp3.*
import io.livekit.android.room.track.LocalVideoTrack
import io.livekit.android.room.track.Track
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

class MeetingActivity : Activity() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private lateinit var page: LinearLayout
    private lateinit var status: TextView
    private lateinit var endpoint: EditText
    private lateinit var nameField: EditText
    private lateinit var invite: EditText
    private lateinit var caption: TextView
    private lateinit var chat: TextView
    private lateinit var pictures: LinearLayout
    private lateinit var recording: LinearLayout
    private lateinit var files: LinearLayout
    private val renderers = mutableMapOf<String, Pair<VideoTrack,TextureViewRenderer>>()
    private var base = ""
    private var token = ""
    private var member = ""
    private var down: Room? = null
    private var up: Room? = null
    private var refresh: Job? = null
    private var raised = false
    private var listen = true
    private var activeFile = ""
    private var fileSignature = ""
    private val socketClient = OkHttpClient.Builder().followRedirects(false).followSslRedirects(false).build()
    private var subtitles: WebSocket? = null
    private var nextSubtitleAttempt = 0L
    private var captionSequence = -1
    private var retryAt = 0L
    private var retryDelay = 1000L
    private var shareCamera = false
    private var shareMic = false

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        page = LinearLayout(this).apply { orientation=LinearLayout.VERTICAL; setPadding(28,28,28,28) }
        setContentView(ScrollView(this).apply { addView(page); fitsSystemWindows=true })
        status = TextView(this)
        admission()
    }

    private fun label(id:Int) = TextView(this).also { it.setText(id); page.addView(it) }
    private fun field(id:Int) = EditText(this).also { it.setHint(id); it.isSingleLine=true; page.addView(it) }
    private fun button(parent:LinearLayout,id:Int, run:suspend ()->Unit) = Button(this).also { b ->
        b.setText(id); parent.addView(b)
        b.setOnClickListener {
            b.isEnabled=false
            scope.launch {
                try { run() } catch (e: CancellationException) { throw e }
                catch (e: Exception) { status.text=e.localizedMessage }
                finally { b.isEnabled=true }
            }
        }
    }

    private fun admission() {
        page.removeAllViews()
        label(R.string.meeting).textSize=22f
        endpoint=field(R.string.meeting_address)
        nameField=field(R.string.meeting_name)
        invite=field(R.string.meeting_invite)
        val prefs=getSharedPreferences("meeting",MODE_PRIVATE)
        endpoint.setText(prefs.getString("url",""))
        nameField.setText(prefs.getString("name",""))
        button(page,R.string.meeting_join) {
            val url=URL(endpoint.text.toString().trim())
            require(url.protocol=="https" && url.host.isNotBlank() && url.userInfo==null && url.query==null && url.ref==null) { getString(R.string.meeting_https) }
            base=url.toString().trimEnd('/')
            val name=nameField.text.toString().trim()
            val seat=call("join",JSONObject().put("name",name).put("code",invite.text.toString().trim()))
            member=seat.getString("id");token=seat.getString("session")
            prefs.edit().putString("url",base).putString("name",name).apply()
            try {
                val media=call("media")
                down=newRoom()
                down!!.connect(media.getString("url"),media.getString("down"))
                if (media.has("up")) {up=newRoom();up!!.connect(media.getString("url"),media.getString("up"))}
                classroom()
            } catch(e:Exception) {
                try { call("leave") } finally { releaseRooms(); token="" }
                throw e
            }
        }
        page.addView(status)
    }

    private fun newRoom() = LiveKit.create(applicationContext,RoomOptions(adaptiveStream=true,dynacast=true))
    private class HTTPError(val status:Int, detail:String): Exception(detail)
    private fun request(path:String):HttpURLConnection {
        val conn=URL(base+path).openConnection() as HttpURLConnection
        conn.instanceFollowRedirects=false
        conn.connectTimeout=8000;conn.readTimeout=20000
        if(token.isNotEmpty()) conn.setRequestProperty("Authorization","Bearer "+token)
        return conn
    }
    private suspend fun call(action:String, body:JSONObject=JSONObject()):JSONObject = withContext(Dispatchers.IO) {
        val c=request("/v1/"+action)
        try {
            c.requestMethod="POST";c.doOutput=true;c.setRequestProperty("Content-Type","application/json")
            c.outputStream.use { it.write(body.toString().toByteArray()) }
            if(c.responseCode!=200) throw HTTPError(c.responseCode,c.errorStream?.bufferedReader()?.use { it.readText().take(200) } ?: c.responseMessage)
            JSONObject(c.inputStream.bufferedReader().use { it.readText() })
        } finally { c.disconnect() }
    }

    private fun classroom() {
        page.removeAllViews()
        pictures=LinearLayout(this).apply { orientation=LinearLayout.VERTICAL };page.addView(pictures)
        page.addView(status)
        caption=TextView(this).apply { textSize=18f;setTextIsSelectable(true) };page.addView(caption)
        page.addView(Switch(this).apply {
            setText(R.string.meeting_listen);isChecked=listen
            setOnCheckedChangeListener { _,enabled->listen=enabled;updateTracks() }
        })
        if(up!=null) {
            button(page,R.string.meeting_flip) {
                (up?.localParticipant?.getTrackPublication(Track.Source.CAMERA)?.track as? LocalVideoTrack)?.switchCamera()
            }
            button(page,R.string.meeting_toggle_camera) { capture(true) }
            button(page,R.string.meeting_toggle_mic) { capture(false) }
        }
        button(page,R.string.meeting_raise) { call("hand",JSONObject().put("on",!raised));raised=!raised }
        chat=TextView(this);page.addView(chat)
        val message=field(R.string.meeting_message)
        button(page,R.string.meeting_send) { val t=message.text.toString();call("chat",JSONObject().put("text",t));if(message.text.toString()==t) message.setText("") }
        recording=LinearLayout(this).apply { orientation=LinearLayout.VERTICAL;visibility=View.GONE };page.addView(recording)
        val recordVideo=button(recording,R.string.meeting_record_video) {call("record",JSONObject().put("audio",false))}
        val recordAudio=button(recording,R.string.meeting_record_audio) {call("record",JSONObject().put("audio",true))}
        button(recording,R.string.meeting_stop_record) {call("stop")}
        files=LinearLayout(this).apply { orientation=LinearLayout.VERTICAL }; recording.addView(files)
        button(page,R.string.meeting_leave) {call("leave");finish()}
        refresh=scope.launch {
            while(isActive) {
                try {
                    val start=SystemClock.elapsedRealtime()
                    val state=call("state")
                    updateCaption(state);subscribeCaptions()
                    updateTracks()
                    status.text=listOfNotNull(down,up).joinToString(" / "){it.state.name+" · "+it.localParticipant.connectionQuality.name}+" · API "+(SystemClock.elapsedRealtime()-start)+" ms"
                    if(state.optInt("activeRecordings")>0)status.append(" · "+getString(R.string.meeting_recording))
                    val members=state.getJSONArray("members")
                    for(i in 0 until members.length()) {val m=members.getJSONObject(i);if(m.getString("id")==member) {
                        raised=m.getInt("hand")==1
                        recordVideo.visibility=if(m.getInt("record")==1) View.VISIBLE else View.GONE
                        recordAudio.visibility=if(m.getInt("audio_record")==1) View.VISIBLE else View.GONE
                        recording.visibility=if(recordAudio.visibility==View.VISIBLE || recordVideo.visibility==View.VISIBLE) View.VISIBLE else View.GONE
                    }}
                    val lines=state.getJSONArray("chat")
                    chat.text=(0 until lines.length()).joinToString("\n"){ val m=lines.getJSONObject(it);m.getString("name")+" · "+m.getString("text") }
                    val list=state.getJSONArray("recordings")
                    if(list.toString()!=fileSignature) {
                        fileSignature=list.toString();files.removeAllViews()
                        for(i in 0 until list.length()) { val item=list.getJSONObject(i)
                            if(item.optInt("active")==0) button(files,R.string.meeting_save) {
                                activeFile=item.getString("id")
                                val audio=item.getInt("audio")==1
                                startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).setType(if(audio)"audio/ogg" else "video/mp4")
                                    .putExtra(Intent.EXTRA_TITLE,"ScreenLens-"+activeFile+if(audio)".ogg" else ".mp4"),42)
                            }.append(" · "+item.getString("id").takeLast(6))
                        }
                    }
                    recoverMedia()
                } catch(e:CancellationException){throw e}
                catch(e:Exception){status.text=e.localizedMessage;if(e is HTTPError && e.status==401){releaseRooms();token="";admission();break}}
                delay(1000)
            }
        }
    }

    private suspend fun recoverMedia() {
        val lost=listOfNotNull("down" to down,"up" to up).filter{it.second?.state==Room.State.DISCONNECTED}
        if(lost.isEmpty()){retryDelay=1000;return}
        val now=SystemClock.elapsedRealtime()
        if(now<retryAt)return
        retryAt=now+retryDelay;retryDelay=minOf(12000,retryDelay*2)
        val media=call("media")
        for((lane,room) in lost) if(room!=null) {
            room.connect(media.getString("url"),media.getString(lane))
            if(lane=="up"){
                if(shareMic)room.localParticipant.setMicrophoneEnabled(true)
                if(shareCamera)room.localParticipant.setCameraEnabled(true)
            }
        }
    }
    private fun updateCaption(data:JSONObject) {
        val seq=data.getInt("seq")
        if(seq>captionSequence){captionSequence=seq;caption.text=data.getString("caption")}
    }
    private fun subscribeCaptions() {
        val now=SystemClock.elapsedRealtime()
        if(subtitles!=null || now<nextSubtitleAttempt || token.isEmpty()) return
        nextSubtitleAttempt=now+2000
        val request=Request.Builder().url(base+"/v1/captions").header("Authorization","Bearer "+token).build()
        subtitles=socketClient.newWebSocket(request,object:WebSocketListener(){
            override fun onMessage(webSocket:WebSocket,text:String){scope.launch {
                if(subtitles===webSocket)updateCaption(JSONObject(text))
            }}
            override fun onFailure(webSocket:WebSocket,t:Throwable,response:Response?){scope.launch {
                if(subtitles===webSocket)subtitles=null
            }}
            override fun onClosing(webSocket:WebSocket,code:Int,reason:String){webSocket.close(1000,null)}
            override fun onClosed(webSocket:WebSocket,code:Int,reason:String){scope.launch {if(subtitles===webSocket)subtitles=null}}
        })
    }
    private fun updateTracks() {
        val room=down ?: return
        val tracks=room.remoteParticipants.values.flatMap { it.trackPublications.values }.mapNotNull { it.track }
        tracks.filterIsInstance<RemoteAudioTrack>().forEach { it.setVolume(if(listen) 1.0 else 0.0) }
        val videos=tracks.filterIsInstance<VideoTrack>().associateBy { it.sid ?: it.name }
        for((id,pair) in renderers.toMap()) if(videos[id]!==pair.first) {
            pair.first.removeRenderer(pair.second);pictures.removeView(pair.second);pair.second.release();renderers.remove(id)
        }
        for((id,track) in videos) if(!renderers.containsKey(id)) {
            val v=TextureViewRenderer(this);room.initVideoRenderer(v)
            pictures.addView(v,LinearLayout.LayoutParams(-1,(resources.displayMetrics.widthPixels*0.56).toInt()))
            track.addRenderer(v);renderers[id]=track to v
        }
    }
    private suspend fun capture(camera:Boolean) {
        val participant=up?.localParticipant ?: return
        val permission=if(camera) Manifest.permission.CAMERA else Manifest.permission.RECORD_AUDIO
        if(checkSelfPermission(permission)!=PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(permission),if(camera) 40 else 41);return
        }
        if(camera) participant.setCameraEnabled(!participant.isCameraEnabled) else participant.setMicrophoneEnabled(!participant.isMicrophoneEnabled)
        shareCamera=participant.isCameraEnabled;shareMic=participant.isMicrophoneEnabled
        status.text=getString(R.string.meeting_camera_mic,participant.isCameraEnabled.toString(),participant.isMicrophoneEnabled.toString())
    }
    override fun onRequestPermissionsResult(request:Int, permissions:Array<out String>,grants:IntArray) {
        super.onRequestPermissionsResult(request,permissions,grants)
        if(request in 40..41 && grants.firstOrNull()==PackageManager.PERMISSION_GRANTED) scope.launch {
            try{capture(request==40)}catch(e:Exception){status.text=e.localizedMessage}
        }
    }
    override fun onActivityResult(code:Int,result:Int,data:Intent?) {
        super.onActivityResult(code,result,data)
        val uri=data?.data ?: return
        if(code==42 && result==RESULT_OK) scope.launch {
            try { withContext(Dispatchers.IO){
                val c=request("/files/"+activeFile)
                try { check(c.responseCode==200);c.inputStream.use { input -> requireNotNull(contentResolver.openOutputStream(uri)).use { input.copyTo(it) } } }
                finally {c.disconnect()}
            }}catch(e:Exception){status.text=e.localizedMessage}
        }
    }
    private fun releaseRooms() {
        subtitles?.cancel();subtitles=null;captionSequence = -1;shareMic=false;shareCamera=false
        for((track,v) in renderers.values){track.removeRenderer(v);v.release()}
        renderers.clear()
        for(room in listOfNotNull(up,down)){room.disconnect();room.release()}
        up=null;down=null
    }
    override fun onDestroy() {refresh?.cancel();scope.cancel();releaseRooms();super.onDestroy()}
}
