import java.util.Properties

plugins {
    id("com.android.application")
}

// Not in the repository: the address the app starts with, and the key it is signed with.
val local = Properties().apply {
    rootProject.file("local.properties").takeIf { it.exists() }?.inputStream()?.use(::load)
}

android {
    namespace = "comedylocal.player"
    compileSdk = 36

    defaultConfig {
        applicationId = "io.github.emil01001101.comedylocal"
        minSdk = 24
        targetSdk = 36
        versionCode = 1
        versionName = "1.0.0"
        buildConfigField("String", "PLAYLIST", "\"${local.getProperty("playlist", "")}\"")
    }
    buildFeatures.buildConfig = true

    signingConfigs {
        local.getProperty("key.file")?.let { file ->
            create("release") {
                storeFile = file(file)
                storePassword = local.getProperty("key.password")
                keyAlias = "comedylocal"
                keyPassword = local.getProperty("key.password")
            }
        }
    }
    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"))
            signingConfig = signingConfigs.findByName("release")
        }
    }
    androidResources.localeFilters += "en"
}

dependencies {
    implementation("androidx.activity:activity:1.12.4")
    implementation("androidx.core:core:1.18.0")
    implementation("androidx.media3:media3-exoplayer:1.11.2")
    implementation("androidx.media3:media3-exoplayer-hls:1.11.2")
    implementation("androidx.media3:media3-ui:1.11.2")
    testImplementation("junit:junit:4.13.2")
}
