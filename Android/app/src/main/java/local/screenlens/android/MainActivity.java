package local.screenlens.android;

import android.Manifest;
import android.app.*;
import android.os.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.*;
import android.hardware.camera2.*;
import android.media.*;
import android.net.nsd.*;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.util.*;
import android.view.*;
import android.widget.*;
import java.io.*;
import java.net.*;
import java.nio.*;
import java.security.*;
import java.security.cert.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.net.ssl.*;
import org.json.JSONObject;

/** Native Camera2 sender. No WebView and no third-party camera/network SDK. */
public class MainActivity extends Activity {
    private final CaptionMicrophone captionMic = new CaptionMicrophone();
    private Switch micSwitch;
    private volatile boolean micAllowed;
    private volatile boolean micRequested;
    private boolean micPermissionDialog;
    private void updateMicrophone() {
        captionMic.setActive(micAllowed && micRequested && streaming && resumed, () -> runOnUiThread(() -> {
            micSwitch.setChecked(false);
            show(getString(R.string.mic_failed));
        }));
    }
    private TextureView preview;
    private LinearLayout shell;
    private FrameLayout previewContainer;
    private Button fullscreenButton;
    private SeekBar zoomSlider;
    private TextView zoomLabel;
    private boolean fullscreen=false;
    private volatile boolean realtimePriority=true;
    private volatile float zoom=1f,maxZoom=1f;
    private Rect sensorArea;
    private android.util.Range<Float> zoomRange;
    private CaptureRequest.Builder previewRequest;
    private void applyZoom(CaptureRequest.Builder request){
        if(Build.VERSION.SDK_INT>=30 && zoomRange!=null){request.set(CaptureRequest.CONTROL_ZOOM_RATIO,Math.max(zoomRange.getLower(),Math.min(zoomRange.getUpper(),zoom)));return;}
        Rect area=sensorArea;if(area==null)return;
        int width=Math.max(2,Math.round(area.width()/zoom)),height=Math.max(2,Math.round(area.height()/zoom));
        int left=area.left+(area.width()-width)/2,top=area.top+(area.height()-height)/2;
        request.set(CaptureRequest.SCALER_CROP_REGION,new Rect(left,top,left+width,top+height));
    }
    private final Runnable zoomUpdate=()->{try{if(previewRequest!=null&&this.capture!=null){applyZoom(previewRequest);this.capture.setRepeatingRequest(previewRequest.build(),null,this.worker);}}catch(Exception error){show(error.getMessage());}};
    private void setZoom(float value){
        zoom=Math.max(1f,Math.min(maxZoom,value));
        if(zoomLabel!=null)zoomLabel.setText(String.format(Locale.ROOT,"%.2f×",zoom));
        if(zoomSlider!=null)zoomSlider.setProgress(Math.round((zoom-1)/Math.max(0.01f,maxZoom-1)*100));
        worker.removeCallbacks(zoomUpdate);worker.post(zoomUpdate);
    }
    private void setFullscreen(boolean value){
        fullscreen=value;controlScroll.setVisibility(value?View.GONE:View.VISIBLE);fullscreenButton.setText(value?getString(R.string.exit_full):getString(R.string.full_screen));applyLayout();
        if(Build.VERSION.SDK_INT>=30){android.view.WindowInsetsController controller=getWindow().getInsetsController();if(controller!=null){controller.setSystemBarsBehavior(android.view.WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);if(value)controller.hide(WindowInsets.Type.systemBars());else controller.show(WindowInsets.Type.systemBars());}}
        else getWindow().getDecorView().setSystemUiVisibility(value ? View.SYSTEM_UI_FLAG_FULLSCREEN|View.SYSTEM_UI_FLAG_HIDE_NAVIGATION|View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY:View.SYSTEM_UI_FLAG_VISIBLE);
    }
    @Override public boolean onKeyUp(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_ESCAPE && fullscreen) {
            setFullscreen(false);
            return true;
        }
        return super.onKeyUp(keyCode, event);
    }
    @Override public void onBackPressed(){if(fullscreen)setFullscreen(false);else super.onBackPressed();}
    private void scheduleCapture(long delay){worker.removeCallbacks(tick);if(resumed)worker.postDelayed(tick,delay);}

    private ScrollView controlScroll;
    private TextView status;
    private EditText address, port, fingerprint, pairing;
    private LinearLayout devices;
    private CameraManager cameras;
    private CameraDevice camera;
    private CameraCaptureSession capture;
    private ImageReader reader;
    private HandlerThread workerThread;
    private Handler worker;
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final AtomicBoolean sending = new AtomicBoolean(false);
    private volatile SSLSocket socket;
    private volatile boolean streaming = false;
    private volatile boolean resumed = false;
    private volatile int generation = 0;
    private DataOutputStream out;
    private DataInputStream in;
    private String selectedCamera;
    private int sensorOrientation, lensFacing;
    private volatile int qualityLevel=1;
    private int jpegQuality(){return qualityLevel==2?95:qualityLevel==1?90:80;}
    private void setQuality(int level){qualityLevel=Math.max(0,Math.min(2,level));getPreferences(MODE_PRIVATE).edit().putInt("quality",qualityLevel).apply();openCamera();}
    private Size chooseSize(Size[] sizes){long target=qualityLevel==2?3840L*2160:qualityLevel==1?1920L*1080:1280L*720;return Collections.min(Arrays.asList(sizes),Comparator.comparingDouble(s->Math.abs((long)s.getWidth()*s.getHeight()-target)+target*Math.abs((double)s.getWidth()/s.getHeight()-16.0/9)*0.7));}
    private volatile int manualTurns = 0;
    private volatile int displayDegrees = 0;
    private OrientationEventListener orientation;
    private NsdManager nsd;
    private volatile ServerSocket invitationServer;
    private NsdManager.RegistrationListener registration;
    private long lastInvitation=0;
    private void advertiseCamera(){
        if(nsd==null)nsd=(NsdManager)getSystemService(NSD_SERVICE);
        new Thread(()->{
            try{
                ConnectivityManager connectivity=(ConnectivityManager)getSystemService(CONNECTIVITY_SERVICE);
                InetAddress local=null;
                for(Network network:connectivity.getAllNetworks()){
                    NetworkCapabilities capabilities=connectivity.getNetworkCapabilities(network);
                    LinkProperties properties=connectivity.getLinkProperties(network);
                    if(capabilities==null||properties==null||!capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI))continue;
                    for(LinkAddress address:properties.getLinkAddresses())if(address.getAddress() instanceof Inet4Address&&!address.getAddress().isLoopbackAddress()){local=address.getAddress();break;}
                    if(local!=null)break;
                }
                if(local==null){show(getString(R.string.no_wifi));return;}
                ServerSocket server=new ServerSocket();server.bind(new InetSocketAddress(local,0));invitationServer=server;
                NsdServiceInfo service=new NsdServiceInfo();service.setServiceName(Build.MANUFACTURER+" "+Build.MODEL+" ScreenLens");service.setServiceType("_screenlens-cam._tcp.");service.setPort(server.getLocalPort());
                registration=new NsdManager.RegistrationListener(){
                    public void onRegistrationFailed(NsdServiceInfo i,int e){show(getString(R.string.advertise_failed)+e);}
                    public void onUnregistrationFailed(NsdServiceInfo i,int e){}
                    public void onServiceRegistered(NsdServiceInfo i){if(!resumed){try{nsd.unregisterService(this);}catch(Exception ignored){}}else show(getString(R.string.advertised)+i.getServiceName()+getString(R.string.select_on_mac));}
                    public void onServiceUnregistered(NsdServiceInfo i){}
                };
                nsd.registerService(service,NsdManager.PROTOCOL_DNS_SD,registration);
                while(resumed&&!server.isClosed()){
                    try(Socket client=server.accept()){
                        client.setSoTimeout(3000);
                        if(System.currentTimeMillis()-lastInvitation<5000)continue;
                        DataInputStream input=new DataInputStream(client.getInputStream());int length=input.readInt();if(length<1||length>2048)continue;
                        byte[] data=new byte[length];input.readFully(data);JSONObject request=new JSONObject(new String(data,"UTF-8"));
                        int remotePort=Integer.parseInt(request.getString("port"));String remotePin=request.getString("pin").toUpperCase(Locale.ROOT);
                        if(remotePort<1||remotePort>65535||!remotePin.matches("[0-9A-F]{16}|[0-9A-F]{64}"))continue;
                        String remoteHost=client.getInetAddress().getHostAddress();String remoteName=request.optString("name","Mac");lastInvitation=System.currentTimeMillis();
                        client.getOutputStream().write(1);client.getOutputStream().flush();
                        runOnUiThread(()->{if(!resumed)return;new AlertDialog.Builder(this).setTitle(getString(R.string.invite_title)).setMessage(getString(R.string.device)+remoteName+getString(R.string.check_pin)+remotePin+getString(R.string.invite_help))
                          .setPositiveButton(getString(R.string.use_mac),(dialog,which)->{address.setText(remoteHost);port.setText(String.valueOf(remotePort));fingerprint.setText(remotePin);pairing.setText("");show(getString(R.string.address_ready));})
                          .setNegativeButton(getString(R.string.decline),null).show();});
                    }catch(Exception ignored){if(!resumed)break;}
                }
            }catch(Exception error){if(resumed)show(getString(R.string.discover_camera_failed)+error.getMessage());}
        },"ScreenLensDiscovery").start();
    }
    private void stopAdvertisement(){
        ServerSocket server=invitationServer;invitationServer=null;if(server!=null)try{server.close();}catch(Exception ignored){}
        if(nsd!=null&&registration!=null)try{nsd.unregisterService(registration);}catch(Exception ignored){}
        registration=null;
    }
    private NsdManager.DiscoveryListener discovery;
    private final Map<String,NsdServiceInfo> found = new LinkedHashMap<>();
    private boolean resolving = false;
    private final ArrayDeque<NsdServiceInfo> resolveQueue = new ArrayDeque<>();
    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (!resumed) return;
            if (streaming && capture != null && camera != null && reader != null && sending.compareAndSet(false,true)) {
                try {
                    CaptureRequest.Builder request;
                    try{request=camera.createCaptureRequest(realtimePriority?CameraDevice.TEMPLATE_VIDEO_SNAPSHOT:CameraDevice.TEMPLATE_STILL_CAPTURE);}catch(Exception unsupported){request=camera.createCaptureRequest(CameraDevice.TEMPLATE_STILL_CAPTURE);}
                    applyZoom(request);
                    request.addTarget(reader.getSurface());
                    request.set(CaptureRequest.CONTROL_AF_MODE,CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO);
                    request.set(CaptureRequest.JPEG_QUALITY,(byte)jpegQuality());
                    int adjusted = lensFacing == CameraCharacteristics.LENS_FACING_FRONT ? displayDegrees : -displayDegrees;
                    request.set(CaptureRequest.JPEG_ORIENTATION,(sensorOrientation+adjusted+manualTurns*90+360)%360);
                    capture.capture(request.build(),new CameraCaptureSession.CaptureCallback() {
                        @Override public void onCaptureFailed(CameraCaptureSession session,CaptureRequest request,CaptureFailure failure) { sending.set(false); }
                    },worker);
                } catch (Exception error) { sending.set(false); show(error.getMessage()); }
            }
            if(resumed)scheduleCapture(realtimePriority?20:(qualityLevel==2?125:qualityLevel==1?80:50)); // ACK completion also immediately requests the next fresh capture.
        }
    };
    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved); getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        qualityLevel=getPreferences(MODE_PRIVATE).getInt("quality",1);
        cameras=(CameraManager)getSystemService(CAMERA_SERVICE);
        workerThread=new HandlerThread("ScreenLensCamera");workerThread.start();worker=new Handler(workerThread.getLooper());
        LinearLayout root=new LinearLayout(this);root.setOrientation(LinearLayout.VERTICAL);root.setPadding(dp(12),dp(8),dp(12),dp(8));
        TextView title=new TextView(this);title.setText(getString(R.string.sender_title));title.setTextSize(20);root.addView(title);
        preview=new TextureView(this);
        previewContainer=new FrameLayout(this);previewContainer.addView(preview,new FrameLayout.LayoutParams(-1,-1));
        LinearLayout previewBar=new LinearLayout(this);previewBar.setPadding(8,4,8,4);previewBar.setBackgroundColor(0x99000000);
        fullscreenButton=new Button(this);fullscreenButton.setText(getString(R.string.full_screen));fullscreenButton.setOnClickListener(v->setFullscreen(!fullscreen));previewBar.addView(fullscreenButton);
        zoomLabel=new TextView(this);zoomLabel.setText("1.00×");zoomLabel.setTextColor(Color.WHITE);previewBar.addView(zoomLabel);
        zoomSlider=new SeekBar(this);zoomSlider.setContentDescription(getString(R.string.zoom_accessibility));zoomSlider.setMax(100);previewBar.addView(zoomSlider,new LinearLayout.LayoutParams(0,-2,1));
        zoomSlider.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener(){public void onProgressChanged(SeekBar bar,int progress,boolean user){if(user)setZoom(1+(maxZoom-1)*progress/100f);}public void onStartTrackingTouch(SeekBar b){}public void onStopTrackingTouch(SeekBar b){}});
        FrameLayout.LayoutParams barLayout=new FrameLayout.LayoutParams(-1,-2,Gravity.BOTTOM);previewContainer.addView(previewBar,barLayout);
        ScaleGestureDetector pinch=new ScaleGestureDetector(this,new ScaleGestureDetector.SimpleOnScaleGestureListener(){@Override public boolean onScale(ScaleGestureDetector detector){setZoom(zoom*detector.getScaleFactor());return true;}});
        preview.setOnTouchListener((view,event)->{pinch.onTouchEvent(event);if(event.getAction()==android.view.MotionEvent.ACTION_UP)view.performClick();return true;});
        LinearLayout buttons=new LinearLayout(this);
        button(buttons,getString(R.string.rear_camera),()->chooseCamera(CameraCharacteristics.LENS_FACING_BACK));
        button(buttons,getString(R.string.front_camera),()->chooseCamera(CameraCharacteristics.LENS_FACING_FRONT));
        button(buttons,getString(R.string.rotate),()->{manualTurns=(manualTurns+1)%4;transformPreview();show(getString(R.string.rotation_offset)+manualTurns*90+"°");});root.addView(buttons);
        LinearLayout qualityButtons=new LinearLayout(this);button(qualityButtons,getString(R.string.quality_low),()->setQuality(0));button(qualityButtons,getString(R.string.quality_high),()->setQuality(1));button(qualityButtons,getString(R.string.quality_detail),()->setQuality(2));root.addView(qualityButtons);
        Switch instant=new Switch(this);instant.setText(getString(R.string.realtime));instant.setChecked(true);instant.setOnCheckedChangeListener((button,checked)->{realtimePriority=checked;worker.post(()->scheduleCapture(0));});root.addView(instant);
        micSwitch = new Switch(this);
        micSwitch.setText(R.string.caption_mic);
        micSwitch.setOnCheckedChangeListener((button, checked) -> {
            if (checked && checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                micPermissionDialog = true;
                requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 2);
                return;
            }
            micAllowed = checked;
            updateMicrophone();
        });
        root.addView(micSwitch);
        button(root,getString(R.string.meeting),()->startActivity(new android.content.Intent(this,MeetingActivity.class)));
        TextView qualityHint=new TextView(this);qualityHint.setText(getString(R.string.quality_hint));root.addView(qualityHint);
        address=field(root,getString(R.string.mac_address),false);port=field(root,getString(R.string.port),true);port.setText("49778");
        fingerprint=field(root,getString(R.string.fingerprint_hint),false);pairing=field(root,getString(R.string.code_hint),true);
        devices=new LinearLayout(this);devices.setOrientation(LinearLayout.VERTICAL);root.addView(devices);
        LinearLayout connect=new LinearLayout(this);button(connect,getString(R.string.discover),this::discover);button(connect,getString(R.string.usb_direct),()->new AlertDialog.Builder(this).setTitle(getString(R.string.select_channel)).setItems(new String[]{getString(R.string.first_channel),getString(R.string.second_channel)},(dialog,which)->{address.setText("127.0.0.1");port.setText(which==0?"49777":"49776");show(getString(R.string.usb_hint));}).show());root.addView(connect);
        LinearLayout sharingActions=new LinearLayout(this);button(sharingActions,getString(R.string.share),this::connect);button(sharingActions,getString(R.string.stop),this::disconnect);root.addView(sharingActions);
        status=new TextView(this);status.setText(getString(R.string.setup_hint));status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);root.addView(status);
        shell=new LinearLayout(this); controlScroll=new ScrollView(this);controlScroll.addView(root);
        shell.addView(previewContainer);shell.addView(controlScroll);setContentView(shell);
        shell.addOnLayoutChangeListener((v,l,t,r,b,ol,ot,or,ob)->{
            if(r-l!=or-ol || b-t!=ob-ot) applyLayout();
        });
        applyLayout();
        shell.setOnApplyWindowInsetsListener((view,insets)->{
            if(Build.VERSION.SDK_INT>=30){android.graphics.Insets bars=insets.getInsets(WindowInsets.Type.systemBars()|WindowInsets.Type.displayCutout());view.setPadding(bars.left,bars.top,bars.right,bars.bottom);}
            else view.setPadding(insets.getSystemWindowInsetLeft(),insets.getSystemWindowInsetTop(),insets.getSystemWindowInsetRight(),insets.getSystemWindowInsetBottom());
            return insets;
        });
        orientation=new OrientationEventListener(this) { public void onOrientationChanged(int value) { if(preview!=null && getWindowManager().getDefaultDisplay().getRotation()*90!=displayDegrees) runOnUiThread(MainActivity.this::transformPreview); } };
        preview.setSurfaceTextureListener(new TextureView.SurfaceTextureListener() {
            public void onSurfaceTextureAvailable(SurfaceTexture t,int w,int h){chooseCamera(CameraCharacteristics.LENS_FACING_BACK);}
            public void onSurfaceTextureSizeChanged(SurfaceTexture t,int w,int h){transformPreview();}
            public boolean onSurfaceTextureDestroyed(SurfaceTexture t){worker.post(MainActivity.this::closeCamera);return true;}
            public void onSurfaceTextureUpdated(SurfaceTexture t){}
        });
        if(checkSelfPermission(Manifest.permission.CAMERA)!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{Manifest.permission.CAMERA},1);
    }
    private int dp(int value) { return Math.round(value*getResources().getDisplayMetrics().density); }
    private void applyLayout() {
        int width=shell.getWidth()-shell.getPaddingLeft()-shell.getPaddingRight();
        int height=shell.getHeight()-shell.getPaddingTop()-shell.getPaddingBottom();
        if(width<=0 || height<=0) return;
        // Use usable window space so split screen and large phones get the same treatment.
        boolean sideBySide=width>=height && width>=dp(480) && !fullscreen;
        shell.setOrientation(sideBySide?LinearLayout.HORIZONTAL:LinearLayout.VERTICAL);
        int controls=sideBySide ? Math.min(dp(370),Math.round(width*0.46f))
                                : Math.min(dp(400),Math.round(height*0.5f));
        previewContainer.setLayoutParams(new LinearLayout.LayoutParams(sideBySide?0:-1,sideBySide?-1:0,1));
        controlScroll.setLayoutParams(new LinearLayout.LayoutParams(sideBySide?controls:-1,sideBySide?-1:controls));
    }
    @Override public void onConfigurationChanged(android.content.res.Configuration configuration){super.onConfigurationChanged(configuration);applyLayout();transformPreview();}
    private EditText field(LinearLayout parent,String hint,boolean number){EditText e=new EditText(this);e.setSingleLine(true);e.setHint(hint);if(number)e.setInputType(2);parent.addView(e);return e;}
    private void button(LinearLayout parent,String text,Runnable action){Button b=new Button(this);b.setText(text);b.setOnClickListener(v->action.run());b.setMinWidth(0);b.setMinimumWidth(0);b.setMinHeight(dp(48));
        if(parent.getOrientation()==LinearLayout.HORIZONTAL) parent.addView(b,new LinearLayout.LayoutParams(0,-2,1));
        else parent.addView(b);}
    private void show(String text){runOnUiThread(()->status.setText(text==null?getString(R.string.action_failed):text));}
    @Override public void onRequestPermissionsResult(int r,String[] p,int[] g){super.onRequestPermissionsResult(r,p,g);if(r==2){
            micPermissionDialog=false;
            micAllowed=g.length>0 && g[0]==PackageManager.PERMISSION_GRANTED && micSwitch.isChecked();
            micSwitch.setChecked(micAllowed);
            if(!micAllowed)show(getString(R.string.mic_failed));
            updateMicrophone();return;
        }
        if(r==1&&g.length>0&&g[0]==PackageManager.PERMISSION_GRANTED&&preview.isAvailable())chooseCamera(CameraCharacteristics.LENS_FACING_BACK);}
    private void chooseCamera(int facing){
        if(checkSelfPermission(Manifest.permission.CAMERA)!=PackageManager.PERMISSION_GRANTED)return;
        try {for(String id:cameras.getCameraIdList()){CameraCharacteristics c=cameras.getCameraCharacteristics(id);Integer f=c.get(CameraCharacteristics.LENS_FACING);if(f!=null&&f==facing){selectedCamera=id;openCamera();return;}}show(getString(R.string.no_camera));}catch(Exception e){show(e.getMessage());}
    }
    private void openCamera(){
        if(!preview.isAvailable())return;
        final int version=++generation;
        worker.post(()->{
            if(checkSelfPermission(Manifest.permission.CAMERA)!=PackageManager.PERMISSION_GRANTED)return;
            closeCamera();
            try {
                CameraCharacteristics info=cameras.getCameraCharacteristics(selectedCamera);
                sensorOrientation=info.get(CameraCharacteristics.SENSOR_ORIENTATION);lensFacing=info.get(CameraCharacteristics.LENS_FACING);
                sensorArea=info.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE);zoomRange=Build.VERSION.SDK_INT>=30 ? info.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE):null;Float supportedZoom=info.get(CameraCharacteristics.SCALER_AVAILABLE_MAX_DIGITAL_ZOOM);maxZoom=zoomRange!=null ? Math.min(8f,zoomRange.getUpper()):supportedZoom==null?1f:Math.max(1f,Math.min(8f,supportedZoom));zoom=Math.min(zoom,maxZoom);runOnUiThread(()->setZoom(zoom));
                android.hardware.camera2.params.StreamConfigurationMap map=info.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
                Size[] sizes=map.getOutputSizes(ImageFormat.JPEG);
                Size chosen=chooseSize(sizes);
                show(getString(R.string.capture)+chosen.getWidth()+"×"+chosen.getHeight()+" · JPEG "+jpegQuality()+getString(R.string.backpressure));
                reader=ImageReader.newInstance(chosen.getWidth(),chosen.getHeight(),ImageFormat.JPEG,2);
                reader.setOnImageAvailableListener(source->{
                    Image image=source.acquireLatestImage();if(image==null){sending.set(false);return;}
                    byte[] bytes;
                    try{ByteBuffer buffer=image.getPlanes()[0].getBuffer();bytes=new byte[buffer.remaining()];buffer.get(bytes);}finally{image.close();}
                    if(lensFacing==CameraCharacteristics.LENS_FACING_FRONT){
                        try{
                            ExifInterface exif=new ExifInterface(new ByteArrayInputStream(bytes));int exifOrientation=exif.getAttributeInt(ExifInterface.TAG_ORIENTATION,ExifInterface.ORIENTATION_NORMAL);
                            Bitmap bitmap=BitmapFactory.decodeByteArray(bytes,0,bytes.length);Matrix transform=new Matrix();
                            if(exifOrientation==ExifInterface.ORIENTATION_ROTATE_90)transform.postRotate(90);else if(exifOrientation==ExifInterface.ORIENTATION_ROTATE_180)transform.postRotate(180);else if(exifOrientation==ExifInterface.ORIENTATION_ROTATE_270)transform.postRotate(270);
                            transform.postScale(-1,1);Bitmap mirrored=Bitmap.createBitmap(bitmap,0,0,bitmap.getWidth(),bitmap.getHeight(),transform,true);ByteArrayOutputStream encoded=new ByteArrayOutputStream();mirrored.compress(Bitmap.CompressFormat.JPEG,jpegQuality(),encoded);bytes=encoded.toByteArray();if(mirrored!=bitmap)mirrored.recycle();bitmap.recycle();
                        }catch(Exception error){sending.set(false);show(getString(R.string.front_failed)+error.getMessage());return;}
                    }
                    final byte[] frameBytes=bytes;
                    if(!streaming){sending.set(false);return;}
                    network.execute(()->{try{if(streaming&&out!=null){byte[] packet=captionMic.pack(frameBytes);out.writeInt(packet.length);out.write(packet);out.flush();int command=in.read();if(command==2||command==3)runOnUiThread(()->chooseCamera(command==2?CameraCharacteristics.LENS_FACING_FRONT:CameraCharacteristics.LENS_FACING_BACK));else if(command>=4&&command<=6)runOnUiThread(()->setQuality(command-4));else if(command==9||command==10){micRequested=command==9;updateMicrophone();}else if(command!=1)throw new IOException(getString(R.string.disconnected));}}catch(Exception e){disconnect();show(getString(R.string.transfer_failed)+e.getMessage());}finally{sending.set(false);if(realtimePriority&&resumed)worker.post(()->scheduleCapture(0));}});
                },worker);
                cameras.openCamera(selectedCamera,new CameraDevice.StateCallback(){
                    @Override public void onOpened(CameraDevice device){if(version!=generation){device.close();return;}camera=device;configure();}
                    @Override public void onDisconnected(CameraDevice device){device.close();camera=null;show(getString(R.string.camera_disconnected));}
                    @Override public void onError(CameraDevice device,int error){device.close();camera=null;show(getString(R.string.camera_error)+error);}
                },worker);
            }catch(Exception e){show(e.getMessage());}
        });
    }
    private void configure(){try{
        Size[] sizes=cameras.getCameraCharacteristics(selectedCamera).get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP).getOutputSizes(SurfaceTexture.class);
        Size size=Collections.min(Arrays.asList(sizes),Comparator.comparingLong(s->Math.abs((long)s.getWidth()*s.getHeight()-1280L*720)));
        SurfaceTexture texture=preview.getSurfaceTexture();if(texture==null)return;texture.setDefaultBufferSize(size.getWidth(),size.getHeight());Surface surface=new Surface(texture);
        camera.createCaptureSession(Arrays.asList(surface,reader.getSurface()),new CameraCaptureSession.StateCallback(){
            public void onConfigured(CameraCaptureSession session){capture=session;try{CaptureRequest.Builder request=camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);request.addTarget(surface);applyZoom(request);previewRequest=request;request.set(CaptureRequest.CONTROL_AF_MODE,CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO);session.setRepeatingRequest(request.build(),null,worker);runOnUiThread(()->transformPreview());}catch(Exception e){show(e.getMessage());}}
            public void onConfigureFailed(CameraCaptureSession session){if(qualityLevel>0){runOnUiThread(()->{show(getString(R.string.quality_retry));setQuality(qualityLevel-1);});}else show(getString(R.string.unsupported));}
        },worker);
    }catch(Exception e){show(e.getMessage());}}
    private void transformPreview(){if(preview==null)return;Matrix matrix=new Matrix();int rotation=getWindowManager().getDefaultDisplay().getRotation();displayDegrees=rotation*90;if(rotation==Surface.ROTATION_90||rotation==Surface.ROTATION_270)matrix.postRotate(rotation==Surface.ROTATION_90?-90:90,preview.getWidth()/2f,preview.getHeight()/2f);else if(rotation==Surface.ROTATION_180)matrix.postRotate(180,preview.getWidth()/2f,preview.getHeight()/2f);matrix.postRotate(manualTurns*90,preview.getWidth()/2f,preview.getHeight()/2f);if(lensFacing==CameraCharacteristics.LENS_FACING_FRONT)matrix.postScale(-1,1,preview.getWidth()/2f,preview.getHeight()/2f);preview.setTransform(matrix);}
    private void closeCamera(){previewRequest=null;if(capture!=null){capture.close();capture=null;}if(camera!=null){camera.close();camera=null;}if(reader!=null){reader.close();reader=null;}sending.set(false);}
    private void discover(){
        if(invitationServer==null)advertiseCamera();
        if(nsd==null)nsd=(NsdManager)getSystemService(NSD_SERVICE);
        if(discovery!=null){try{nsd.stopServiceDiscovery(discovery);}catch(Exception ignored){}}
        devices.removeAllViews();found.clear();
        discovery=new NsdManager.DiscoveryListener(){
            public void onDiscoveryStarted(String type){show(getString(R.string.discovering));}
            public void onServiceFound(NsdServiceInfo service){if(service.getServiceType().contains("_screenlens._tcp")){runOnUiThread(()->{resolveQueue.add(service);resolveNext();});}}
            public void onServiceLost(NsdServiceInfo service){runOnUiThread(()->{found.remove(service.getServiceName());renderDevices();});}
            public void onDiscoveryStopped(String type){}
            public void onStartDiscoveryFailed(String type,int code){show(getString(R.string.discover_failed)+code+getString(R.string.manual_address));}
            public void onStopDiscoveryFailed(String type,int code){}
        };nsd.discoverServices("_screenlens._tcp.",NsdManager.PROTOCOL_DNS_SD,discovery);
    }
    private void resolveNext(){if(resolving||resolveQueue.isEmpty())return;resolving=true;nsd.resolveService(resolveQueue.remove(),new NsdManager.ResolveListener(){
        public void onResolveFailed(NsdServiceInfo info,int error){runOnUiThread(()->{resolving=false;resolveNext();});}
        public void onServiceResolved(NsdServiceInfo info){runOnUiThread(()->{found.put(info.getServiceName(),info);renderDevices();resolving=false;resolveNext();});}
    });}
    private void renderDevices(){devices.removeAllViews();for(NsdServiceInfo info:found.values())button(devices,info.getServiceName(),()->{address.setText(info.getHost().getHostAddress());port.setText(String.valueOf(info.getPort()));show(getString(R.string.receiver_selected));});}
    private void connect(){
        final String host=address.getText().toString().trim(), pin=fingerprint.getText().toString().replaceAll("[^a-fA-F0-9]","").toUpperCase(Locale.ROOT), code=pairing.getText().toString().trim();
        final int targetPort;try{targetPort=Integer.parseInt(port.getText().toString());if(targetPort<1||targetPort>65535)throw new Exception();}catch(Exception e){show(getString(R.string.invalid_port));return;}
        if(pin.length()!=16&&pin.length()!=64){show(getString(R.string.invalid_pin));return;}if(!code.matches("[0-9]{6}")){show(getString(R.string.invalid_code));return;}
        if(socket!=null || streaming)disconnect();show(getString(R.string.connecting));
        network.execute(()->{try{
            if (!resumed) throw new IOException("App is not in foreground");
            TrustManager[] trust={new X509TrustManager(){
                public X509Certificate[] getAcceptedIssuers(){return new X509Certificate[0];}
                public void checkClientTrusted(X509Certificate[] chain,String auth)throws CertificateException{throw new CertificateException(getString(R.string.client_auth));}
                public void checkServerTrusted(X509Certificate[] chain,String auth)throws CertificateException{try{if(chain.length==0)throw new CertificateException(getString(R.string.no_cert));chain[0].checkValidity();byte[] digest=MessageDigest.getInstance("SHA-256").digest(chain[0].getEncoded());StringBuilder hex=new StringBuilder();for(byte b:digest)hex.append(String.format(Locale.ROOT,"%02X",b&255));if(!MessageDigest.isEqual(hex.substring(0,pin.length()).getBytes("US-ASCII"),pin.getBytes("US-ASCII")))throw new CertificateException(getString(R.string.pin_mismatch));}catch(CertificateException e){throw e;}catch(Exception e){throw new CertificateException(e);}}
            }};
            SSLContext context=SSLContext.getInstance("TLS");context.init(null,trust,new SecureRandom());
            SSLSocket next=(SSLSocket)context.getSocketFactory().createSocket();socket=next;next.setTcpNoDelay(true);next.connect(new InetSocketAddress(host,targetPort),8000);next.setSoTimeout(10000);next.startHandshake();
            out=new DataOutputStream(next.getOutputStream());in=new DataInputStream(next.getInputStream());
            byte[] hello=new JSONObject().put("token",code).put("captionAudio","pcm16.16k").put("name",Build.MANUFACTURER+" "+Build.MODEL).toString().getBytes("UTF-8");out.writeInt(hello.length);out.write(hello);out.flush();if(in.read()!=1)throw new IOException(getString(R.string.code_mismatch));
            if (!resumed) throw new IOException("App is not in foreground");
            streaming=true;show(getString(R.string.sharing));
        }catch(Exception e){disconnect();show(getString(R.string.connect_failed)+(e instanceof java.net.SocketTimeoutException?getString(R.string.timeout):e instanceof java.net.ConnectException?getString(R.string.unreachable):e.getMessage()==null?e.getClass().getSimpleName():e.getMessage()));}});
    }
    private void disconnect(){streaming=false;micRequested=false;micAllowed=false;updateMicrophone();runOnUiThread(()->micSwitch.setChecked(false));SSLSocket previous=socket;socket=null;if(previous!=null)try{previous.close();}catch(IOException ignored){}show(getString(R.string.stopped));}
    @Override protected void onResume(){super.onResume();if(resumed)return;resumed=true;orientation.enable();advertiseCamera();worker.post(tick);if(preview.isAvailable()&&selectedCamera!=null)openCamera();}
    @Override protected void onPause(){super.onPause();if(!micPermissionDialog)suspendCapture();}
    @Override protected void onStop(){super.onStop();if(resumed)suspendCapture();}
    private void suspendCapture(){resumed=false;orientation.disable();stopAdvertisement();disconnect();worker.removeCallbacks(tick);worker.post(this::closeCamera);}
    @Override protected void onDestroy(){super.onDestroy();if(nsd!=null&&discovery!=null)try{nsd.stopServiceDiscovery(discovery);}catch(Exception ignored){}disconnect();captionMic.close();workerThread.quitSafely();network.shutdownNow();}
}
