# Keep NoBorders entry points, manifest components, and reflection-accessed classes
-keepattributes Signature,InnerClasses,EnclosingMethod,RuntimeVisibleAnnotations,RuntimeVisibleParameterAnnotations,SourceFile,LineNumberTable
-keep class kotlin.Metadata { *; }

-keep class com.noborders.app.ui.MainActivity { *; }
-keep class com.noborders.app.ui.PortraitCaptureActivity { *; }
-keep class com.noborders.app.ui.player.** { *; }
-keep class com.noborders.app.service.** { *; }
-keep class com.noborders.app.storage.NoBordersDocumentsProvider { *; }

# LibVLC JNI bindings (videolan/vlc-android)
-keep class org.videolan.libvlc.** { *; }
-dontwarn org.videolan.libvlc.**

# ZXing & Barcode Scanner
-keep class com.journeyapps.barcodescanner.** { *; }
-keep class com.google.zxing.** { *; }
-dontwarn com.journeyapps.barcodescanner.**
-dontwarn com.google.zxing.**

# OkHttp & Okio
-keepnames class okhttp3.internal.publicsuffix.PublicSuffixDatabase
-dontwarn okhttp3.**
-dontwarn okio.**
-dontwarn org.conscrypt.**
-dontwarn org.bouncycastle.**
-dontwarn org.openjsse.**
-dontwarn javax.annotation.**
-dontwarn java.nio.file.**
-dontwarn org.codehaus.mojo.animal_sniffer.**

# Kotlin Coroutines
-keepnames class kotlinx.coroutines.internal.MainDispatcherFactory
-keepnames class kotlinx.coroutines.CoroutineExceptionHandler
-dontwarn kotlin.**
-dontwarn kotlinx.coroutines.**
