import java.util.Properties

plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

// Version comes from the a2t package itself (src/a2t/__init__.py), same as `a2t --version`.
val repoRoot = rootDir.resolve("../..").canonicalFile
val a2tVersion: String = Regex("""__version__\s*=\s*["']([^"']+)["']""")
    .find(repoRoot.resolve("src/a2t/__init__.py").readText())!!.groupValues[1]
val vParts = a2tVersion.split(".").map { it.takeWhile(Char::isDigit).toIntOrNull() ?: 0 } + listOf(0, 0, 0)
val a2tVersionCode = vParts[0] * 10000 + vParts[1] * 100 + vParts[2]

// Copy the a2t package (without __pycache__) so Chaquopy packages exactly the source tree, unchanged.
val syncA2t = tasks.register<Sync>("syncA2tSources") {
    from(repoRoot.resolve("src")) {
        include("a2t/**")
        exclude("**/__pycache__/**", "**/*.pyc")
    }
    into(layout.buildDirectory.dir("a2t-python"))
}

android {
    namespace = "com.q0s0id.anything2text"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.q0s0id.anything2text"
        minSdk = 24
        targetSdk = 35
        versionCode = a2tVersionCode
        versionName = a2tVersion
        // Chaquopy has no armeabi-v7a/x86 for Python 3.12+, so these are the available ABIs for Python 3.13.
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    // Signing: keystore lives outside the repo. Provide A2T_KEYSTORE, A2T_KS_PASS (and optionally A2T_KEY_ALIAS).
    val ksPath = System.getenv("A2T_KEYSTORE")
    if (ksPath != null) {
        signingConfigs.create("release") {
            storeFile = file(ksPath)
            storePassword = System.getenv("A2T_KS_PASS")
            keyAlias = System.getenv("A2T_KEY_ALIAS") ?: "anything2text"
            keyPassword = System.getenv("A2T_KS_PASS")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (ksPath != null) signingConfig = signingConfigs.getByName("release")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    packaging {
        jniLibs { useLegacyPackaging = true }  // Chaquopy extracts its own libs; keep them extractable on all API levels
    }
    lint { abortOnError = false }
}

chaquopy {
    defaultConfig {
        version = "3.13"
        buildPython("python3.13")
    }
    sourceSets {
        getByName("main") {
            srcDir(syncA2t.map { it.destinationDir })
        }
    }
}

tasks.matching { it.name.startsWith("generate") && it.name.endsWith("PythonRequirements") || it.name.contains("PythonSources") || it.name.contains("PythonAssets") }
    .configureEach { dependsOn(syncA2t) }

dependencies {
    implementation("androidx.core:core:1.15.0")
    implementation("androidx.webkit:webkit:1.12.1")
}
