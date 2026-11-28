package com.q0s0id.anything2text;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.content.FileProvider;
import androidx.core.graphics.Insets;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.webkit.JavaScriptReplyProxy;
import androidx.webkit.WebMessageCompat;
import androidx.webkit.WebViewCompat;
import androidx.webkit.WebViewFeature;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.SecureRandom;
import java.util.Collections;
import java.util.HashSet;

/**
 * Hosts the stock a2t web UI (python -m a2t serve) in a WebView. The Python interpreter (Chaquopy) runs the HTTP
 * server on 127.0.0.1 inside this process; native code only adds file picking, save/share/copy and "open with".
 */
public class MainActivity extends Activity {
    private static final String TAG = "a2t";
    private static final long MAX_BYTES = 64L * 1024 * 1024;  // same limit as the web UI
    private static final int REQ_CHOOSE = 1, REQ_CREATE_DOC = 2;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private WebView web;
    private TextView splash;
    private ValueCallback<Uri[]> chooserCb;
    private String token;
    private int port = -1;
    private boolean pageReady = false;
    private boolean resumed = false;
    private String pendingShared = null;
    private File pendingSaveFile;
    private String pendingSaveName;

    @SuppressLint({"SetJavaScriptEnabled"})
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        byte[] r = new byte[24];
        new SecureRandom().nextBytes(r);
        StringBuilder sb = new StringBuilder();
        for (byte x : r) sb.append(String.format("%02x", x));
        token = sb.toString();

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#FAFAFA"));
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#FAFAFA"));
        web.setVisibility(View.INVISIBLE);
        root.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        splash = new TextView(this);
        splash.setText("anything2text\nstarting Python…");
        splash.setGravity(Gravity.CENTER);
        splash.setTextSize(18);
        splash.setTextColor(Color.parseColor("#14213D"));
        root.addView(splash, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);
        ViewCompat.setOnApplyWindowInsetsListener(root, (v, insets) -> {
            Insets bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() | WindowInsetsCompat.Type.displayCutout());
            Insets ime = insets.getInsets(WindowInsetsCompat.Type.ime());
            v.setPadding(bars.left, bars.top, bars.right, Math.max(bars.bottom, ime.bottom));
            return WindowInsetsCompat.CONSUMED;
        });

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(true);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setBuiltInZoomControls(true);
        s.setDisplayZoomControls(false);
        s.setSupportZoom(true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                Uri u = req.getUrl();
                if ("127.0.0.1".equals(u.getHost()) && u.getPort() == port) return false;
                if ("http".equals(u.getScheme()) || "https".equals(u.getScheme())) {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, u)); } catch (Exception ignored) { }
                }
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onConsoleMessage(android.webkit.ConsoleMessage m) {
                Log.i(TAG, "console: " + m.message() + " (" + m.lineNumber() + ")");
                return true;
            }

            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams params) {
                if (chooserCb != null) chooserCb.onReceiveValue(null);
                chooserCb = cb;
                try {
                    startActivityForResult(params.createIntent(), REQ_CHOOSE);
                } catch (Exception e) {
                    chooserCb = null;
                    toast("No file picker available: " + e.getMessage());
                    return false;
                }
                return true;
            }
        });

        File exports = new File(getCacheDir(), "exports");
        deleteTree(exports);
        deleteTree(new File(getCacheDir(), "shared"));

        final Intent launch = getIntent();
        new Thread(() -> startPython(launch), "a2t-start").start();
    }

    private void startPython(Intent launch) {
        try {
            if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
            PyObject m = Python.getInstance().getModule("a2t_android");
            port = m.callAttr("start", getFilesDir().getAbsolutePath(), getCacheDir().getAbsolutePath(), token, 8765).toInt();
            Log.i(TAG, "a2t ready port=" + port + " version=" + m.callAttr("version") + " formats=" + m.callAttr("formats_count"));
        } catch (Throwable t) {
            Log.e(TAG, "python start failed", t);
            ui.post(() -> splash.setText("Failed to start Python:\n" + t));
            return;
        }
        if (launch != null) stageIncoming(launch);
        ui.post(this::attachBridgeAndLoad);
    }

    private void attachBridgeAndLoad() {
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            WebViewCompat.addWebMessageListener(web, "A2TAndroid",
                    new HashSet<>(Collections.singleton("http://127.0.0.1:" + port)), this::onBridgeMessage);
        } else {
            toast("This WebView is too old for save/share buttons; update Android System WebView.");
        }
        web.loadUrl("http://127.0.0.1:" + port + "/");
        web.setVisibility(View.VISIBLE);
        splash.setVisibility(View.GONE);
    }

    // ---- messages from the page (main frame of our own origin only)
    private void onBridgeMessage(WebView v, WebMessageCompat msg, Uri origin, boolean isMain, JavaScriptReplyProxy reply) {
        if (!isMain || msg.getData() == null) return;
        try {
            JSONObject o = new JSONObject(msg.getData());
            switch (o.getString("op")) {
                case "ready":
                    pageReady = true;
                    web.evaluateJavascript("window.__a2tToken=" + JSONObject.quote(token) + ";", null);
                    flushShared();
                    break;
                case "toast": toast(o.getString("text")); break;
                case "copy": copy(o.getString("text")); break;
                case "save": save(o.getString("id"), o.getString("name"), o.optString("mime", "text/plain")); break;
                case "share": share(o.getString("id"), o.getString("name"), o.optString("mime", "text/plain")); break;
                default: break;
            }
        } catch (Exception e) {
            Log.w(TAG, "bad bridge message", e);
        }
    }

    private void copy(String text) {
        try {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            cm.setPrimaryClip(ClipData.newPlainText("anything2text", text));
            toast("Copied");
        } catch (Throwable t) {  // Binder limit (~1 MB) for very large outputs
            toast("Too large to copy - use Save to Downloads or Share");
        }
    }

    private static String safeName(String n) {
        if (n == null) n = "";
        n = n.replace('\\', '/');
        n = n.substring(n.lastIndexOf('/') + 1).replace("\0", "");
        if (n.isEmpty() || n.equals(".") || n.equals("..")) n = "output.txt";
        return n;
    }

    private File exportFile(String id) {
        if (!id.matches("e\\d+")) return null;
        File f = new File(new File(getCacheDir(), "exports"), id);
        return f.isFile() ? f : null;
    }

    private void save(String id, String name, String mime) {
        final File src = exportFile(id);
        if (src == null) { toast("Export expired"); return; }
        final String fname = safeName(name);
        if (Build.VERSION.SDK_INT >= 29) {
            new Thread(() -> {
                try {
                    ContentValues cv = new ContentValues();
                    cv.put(MediaStore.MediaColumns.DISPLAY_NAME, fname);
                    cv.put(MediaStore.MediaColumns.MIME_TYPE, mime);
                    cv.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
                    Uri u = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
                    if (u == null) throw new IOException("MediaStore insert failed");
                    try (InputStream in = new FileInputStream(src); OutputStream out = getContentResolver().openOutputStream(u)) {
                        copyStream(in, out, Long.MAX_VALUE);
                    }
                    toast("Saved to Downloads/" + fname);
                } catch (Exception e) {
                    toast("Save failed: " + e.getMessage());
                }
            }, "a2t-save").start();
        } else {  // API 24-28: let the user pick the location (no storage permission needed)
            pendingSaveFile = src;
            pendingSaveName = fname;
            Intent i = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType(mime).putExtra(Intent.EXTRA_TITLE, fname);
            try { startActivityForResult(i, REQ_CREATE_DOC); } catch (Exception e) { toast("Save failed: " + e.getMessage()); }
        }
    }

    private void share(String id, String name, String mime) {
        final File src = exportFile(id);
        if (src == null) { toast("Export expired"); return; }
        final String fname = safeName(name);
        new Thread(() -> {
            try {
                File dir = new File(new File(getCacheDir(), "exports"), id + "_share");
                dir.mkdirs();
                File dst = new File(dir, fname);
                try (InputStream in = new FileInputStream(src); OutputStream out = new FileOutputStream(dst)) {
                    copyStream(in, out, Long.MAX_VALUE);
                }
                Uri uri = FileProvider.getUriForFile(this, "com.q0s0id.anything2text.files", dst);
                Intent send = new Intent(Intent.ACTION_SEND).setType(mime).putExtra(Intent.EXTRA_STREAM, uri)
                        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                ui.post(() -> startActivity(Intent.createChooser(send, "Share " + fname)));
            } catch (Exception e) {
                toast("Share failed: " + e.getMessage());
            }
        }, "a2t-share").start();
    }

    // ---- incoming files (Share to / Open with)
    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        new Thread(() -> stageIncoming(intent), "a2t-intake").start();
    }

    @SuppressWarnings("deprecation")
    private void stageIncoming(Intent in) {
        String action = in.getAction();
        Uri uri = null;
        String text = null;
        if (Intent.ACTION_SEND.equals(action)) {
            uri = Build.VERSION.SDK_INT >= 33 ? in.getParcelableExtra(Intent.EXTRA_STREAM, Uri.class) : (Uri) in.getParcelableExtra(Intent.EXTRA_STREAM);
            if (uri == null) text = in.getStringExtra(Intent.EXTRA_TEXT);
        } else if (Intent.ACTION_VIEW.equals(action)) {
            uri = in.getData();
        }
        Log.i(TAG, "incoming action=" + action + " uri=" + uri + " text=" + (text != null));
        if (uri == null && text == null) return;
        File dir = new File(getCacheDir(), "shared");
        dir.mkdirs();
        try {
            String name;
            File dst;
            if (uri != null) {
                name = safeName(displayName(uri));
                dst = new File(dir, name);
                try (InputStream is = getContentResolver().openInputStream(uri); OutputStream os = new FileOutputStream(dst)) {
                    if (is == null) throw new IOException("cannot open " + uri);
                    if (copyStream(is, os, MAX_BYTES) > MAX_BYTES) {
                        dst.delete();
                        toast("File is larger than the 64 MB limit");
                        return;
                    }
                }
            } else {
                name = "shared-text.txt";
                dst = new File(dir, name);
                try (OutputStream os = new FileOutputStream(dst)) { os.write(text.getBytes("UTF-8")); }
            }
            ui.post(() -> { pendingShared = name; flushShared(); });
        } catch (Exception e) {
            toast("Could not read the shared file: " + e.getMessage());
        }
    }

    private String displayName(Uri uri) {
        if ("content".equals(uri.getScheme())) {
            try (Cursor c = getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
                if (c != null && c.moveToFirst() && !c.isNull(0)) return c.getString(0);
            } catch (Exception ignored) { }
        }
        String p = uri.getLastPathSegment();
        return p == null ? "shared.bin" : p;
    }

    private void flushShared() {
        if (pageReady && resumed && pendingShared != null) {
            String n = pendingShared;
            pendingShared = null;
            Log.i(TAG, "opening shared file " + n);
            web.evaluateJavascript("window.a2tShared&&window.a2tShared(" + JSONObject.quote(n) + ");", null);
        }
    }

    // ---- results
    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req == REQ_CHOOSE) {
            if (chooserCb != null) {
                chooserCb.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(res, data));
                chooserCb = null;
            }
        } else if (req == REQ_CREATE_DOC) {
            final File src = pendingSaveFile;
            final String name = pendingSaveName;
            pendingSaveFile = null;
            if (res == RESULT_OK && data != null && data.getData() != null && src != null) {
                final Uri u = data.getData();
                new Thread(() -> {
                    try (InputStream in = new FileInputStream(src); OutputStream out = getContentResolver().openOutputStream(u)) {
                        copyStream(in, out, Long.MAX_VALUE);
                        toast("Saved " + name);
                    } catch (Exception e) {
                        toast("Save failed: " + e.getMessage());
                    }
                }, "a2t-save").start();
            }
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        if (web != null) web.onResume();
        flushShared();  // a file shared while we were stopped is opened once the WebView is running again
    }

    @Override
    protected void onPause() {
        resumed = false;
        super.onPause();
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack(); else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        if (web != null) { web.destroy(); }
        super.onDestroy();
    }

    // ---- helpers
    private void toast(String t) {
        ui.post(() -> Toast.makeText(this, t, Toast.LENGTH_LONG).show());
    }

    /** Copies up to limit bytes; returns the number copied, or limit+1 if the source had more. */
    private static long copyStream(InputStream in, OutputStream out, long limit) throws IOException {
        byte[] buf = new byte[1 << 16];
        long total = 0;
        int n;
        while ((n = in.read(buf)) > 0) {
            total += n;
            if (total > limit) return limit + 1;
            out.write(buf, 0, n);
        }
        return total;
    }

    private static void deleteTree(File f) {
        File[] kids = f.listFiles();
        if (kids != null) for (File k : kids) deleteTree(k);
        f.delete();
    }
}
