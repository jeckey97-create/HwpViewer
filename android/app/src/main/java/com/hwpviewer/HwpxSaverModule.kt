package com.hwpviewer

import android.content.ContentValues
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.provider.OpenableColumns
import com.facebook.react.ReactPackage
import com.facebook.react.bridge.NativeModule
import com.facebook.react.bridge.Promise
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.bridge.ReactContextBaseJavaModule
import com.facebook.react.bridge.ReactMethod
import com.facebook.react.uimanager.ViewManager

/**
 * 폰이 hwpx 를 모르는 종류로 보고 이름을 .bin 으로 바꿔 저장하는 문제를 푼다 (2026-12-16).
 * - getDisplayName: content:// 주소의 진짜 파일 이름
 * - saveAsHwpx: 내용이 zip(PK) 이면 다운로드 폴더에 「이름.hwpx」 로 복사해 둔다
 */
class HwpxSaverModule(private val ctx: ReactApplicationContext) :
  ReactContextBaseJavaModule(ctx) {

  override fun getName() = "HwpxSaver"

  @ReactMethod
  fun getDisplayName(uriString: String, promise: Promise) {
    try {
      promise.resolve(queryName(Uri.parse(uriString)))
    } catch (e: Exception) {
      promise.resolve(null)
    }
  }

  @ReactMethod
  fun saveAsHwpx(uriString: String, promise: Promise) {
    try {
      if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
        promise.reject("OLD_ANDROID", "안드로이드 10 이상에서만 됩니다.")
        return
      }
      val src = Uri.parse(uriString)
      val resolver = ctx.contentResolver
      val bytes = resolver.openInputStream(src)?.use { it.readBytes() }
        ?: throw IllegalStateException("파일을 읽을 수 없습니다.")
      if (bytes.size < 4 || bytes[0] != 'P'.code.toByte() || bytes[1] != 'K'.code.toByte()) {
        promise.reject("NOT_HWPX", "hwpx 파일이 아닙니다.")
        return
      }
      val original = queryName(src) ?: "문서"
      val base = original.replace(Regex("\\.(bin|hwpx|zip)$", RegexOption.IGNORE_CASE), "")
      val newName = "$base.hwpx"

      val values = ContentValues().apply {
        put(MediaStore.Downloads.DISPLAY_NAME, newName)
        // octet-stream 이어야 폰이 확장자를 다시 .bin 으로 바꾸지 않는다
        put(MediaStore.Downloads.MIME_TYPE, "application/octet-stream")
        put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
        put(MediaStore.Downloads.IS_PENDING, 1)
      }
      val dest = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
        ?: throw IllegalStateException("저장할 곳을 만들 수 없습니다.")
      resolver.openOutputStream(dest)?.use { it.write(bytes) }
        ?: throw IllegalStateException("저장할 수 없습니다.")
      values.clear()
      values.put(MediaStore.Downloads.IS_PENDING, 0)
      resolver.update(dest, values, null, null)
      promise.resolve(queryName(dest) ?: newName)
    } catch (e: Exception) {
      promise.reject("SAVE_FAILED", e.message ?: "저장 실패", e)
    }
  }

  private fun queryName(uri: Uri): String? {
    if (uri.scheme == "file") return uri.lastPathSegment
    ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
      ?.use { c ->
        if (c.moveToFirst()) {
          val i = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
          if (i >= 0) return c.getString(i)
        }
      }
    return null
  }
}

class HwpxSaverPackage : ReactPackage {
  override fun createNativeModules(ctx: ReactApplicationContext): List<NativeModule> =
    listOf(HwpxSaverModule(ctx))

  override fun createViewManagers(ctx: ReactApplicationContext): List<ViewManager<*, *>> =
    emptyList()
}
