from pathlib import Path
root=Path(__file__).resolve().parent.parent
project=root/'Companion/ScreenLensCompanion.xcodeproj'
project.mkdir(exist_ok=True)
(project/'project.pbxproj').write_text('''// !$*UTF8*$!
{ archiveVersion = 1; classes = {}; objectVersion = 56; objects = {
A00000000000000000000001 = {isa = PBXProject; buildConfigurationList = A00000000000000000000002; compatibilityVersion = "Xcode 14.0"; developmentRegion = en; knownRegions = (en, Base); mainGroup = A00000000000000000000003; productRefGroup = A00000000000000000000004; projectDirPath = ""; projectRoot = ""; targets = (A00000000000000000000005); };
A00000000000000000000002 = {isa = XCConfigurationList; buildConfigurations = (A00000000000000000000006, A00000000000000000000007); defaultConfigurationIsVisible = 0; defaultConfigurationName = Release; };
A00000000000000000000003 = {isa = PBXGroup; children = (A00000000000000000000008, A00000000000000000000009, A00000000000000000000011, A00000000000000000000013, A00000000000000000000015, A00000000000000000000004); sourceTree = "<group>"; };
A00000000000000000000004 = {isa = PBXGroup; children = (A0000000000000000000000A); name = Products; sourceTree = "<group>"; };
A00000000000000000000005 = {isa = PBXNativeTarget; buildConfigurationList = A0000000000000000000000B; buildPhases = (A0000000000000000000000C, A00000000000000000000016); buildRules = (); dependencies = (); name = ScreenLensCompanion; productName = ScreenLensCompanion; productReference = A0000000000000000000000A; productType = "com.apple.product-type.application"; };
A00000000000000000000006 = {isa = XCBuildConfiguration; buildSettings = {SDKROOT = iphoneos; IPHONEOS_DEPLOYMENT_TARGET = 17.0; SWIFT_VERSION = 5.0;}; name = Debug; };
A00000000000000000000007 = {isa = XCBuildConfiguration; buildSettings = {SDKROOT = iphoneos; IPHONEOS_DEPLOYMENT_TARGET = 17.0; SWIFT_VERSION = 5.0;}; name = Release; };
A00000000000000000000008 = {isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = CompanionApp.swift; sourceTree = "<group>"; };
A00000000000000000000009 = {isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = ../Shared/NearbyLink.swift; sourceTree = "<group>"; };
A0000000000000000000000A = {isa = PBXFileReference; explicitFileType = wrapper.application; includeInIndex = 0; path = ScreenLensCompanion.app; sourceTree = BUILT_PRODUCTS_DIR; };
A0000000000000000000000B = {isa = XCConfigurationList; buildConfigurations = (A0000000000000000000000D, A0000000000000000000000E); defaultConfigurationIsVisible = 0; defaultConfigurationName = Release; };
A0000000000000000000000C = {isa = PBXSourcesBuildPhase; buildActionMask = 2147483647; files = (A0000000000000000000000F, A00000000000000000000010, A00000000000000000000012, A00000000000000000000014); runOnlyForDeploymentPostprocessing = 0; };
A0000000000000000000000D = {isa = XCBuildConfiguration; buildSettings = {LD_RUNPATH_SEARCH_PATHS = "$(inherited) @executable_path/Frameworks"; ASSETCATALOG_COMPILER_APPICON_NAME = AppIcon; GENERATE_INFOPLIST_FILE = NO; INFOPLIST_FILE = Info.plist; PRODUCT_BUNDLE_IDENTIFIER = local.screenlens.companion; PRODUCT_NAME = "$(TARGET_NAME)"; TARGETED_DEVICE_FAMILY = "1,2"; CODE_SIGN_STYLE = Automatic; }; name = Debug; };
A0000000000000000000000E = {isa = XCBuildConfiguration; buildSettings = {LD_RUNPATH_SEARCH_PATHS = "$(inherited) @executable_path/Frameworks"; ASSETCATALOG_COMPILER_APPICON_NAME = AppIcon; GENERATE_INFOPLIST_FILE = NO; INFOPLIST_FILE = Info.plist; PRODUCT_BUNDLE_IDENTIFIER = local.screenlens.companion; PRODUCT_NAME = "$(TARGET_NAME)"; TARGETED_DEVICE_FAMILY = "1,2"; CODE_SIGN_STYLE = Automatic; }; name = Release; };
A0000000000000000000000F = {isa = PBXBuildFile; fileRef = A00000000000000000000008; };
A00000000000000000000010 = {isa = PBXBuildFile; fileRef = A00000000000000000000009; };
A00000000000000000000011 = {isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = PencilOverlay.swift; sourceTree = "<group>"; };
A00000000000000000000012 = {isa = PBXBuildFile; fileRef = A00000000000000000000011; };
A00000000000000000000013 = {isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = DirectCameraLink.swift; sourceTree = "<group>"; };
A00000000000000000000014 = {isa = PBXBuildFile; fileRef = A00000000000000000000013; };
A00000000000000000000015 = {isa = PBXFileReference; lastKnownFileType = folder.assetcatalog; path = Assets.xcassets; sourceTree = "<group>"; };
A00000000000000000000016 = {isa = PBXResourcesBuildPhase; buildActionMask = 2147483647; files = (A00000000000000000000017); runOnlyForDeploymentPostprocessing = 0; };
A00000000000000000000017 = {isa = PBXBuildFile; fileRef = A00000000000000000000015; };
}; rootObject = A00000000000000000000001; }
''')
import plistlib
with (root/'Companion/Info.plist').open('wb') as f:
 plistlib.dump({'CFBundleIdentifier':'$(PRODUCT_BUNDLE_IDENTIFIER)','CFBundleExecutable':'$(EXECUTABLE_NAME)','CFBundleName':'课堂扩屏','CFBundlePackageType':'APPL','CFBundleShortVersionString':'0.20.0','CFBundleVersion':'24','NSCameraUsageDescription':'采集并共享课堂画面，可切换前后摄像头或系统支持的外接摄像头。','NSLocalNetworkUsageDescription':'发现并连接附近的课堂扩屏设备。','NSBonjourServices':['_classroom-lens._tcp','_classroom-lens._udp'],'UILaunchScreen':{},'UISupportedInterfaceOrientations':['UIInterfaceOrientationPortrait','UIInterfaceOrientationPortraitUpsideDown','UIInterfaceOrientationLandscapeLeft','UIInterfaceOrientationLandscapeRight']},f)
