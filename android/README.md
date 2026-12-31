# ComedyLocal for Android

A small player for the channel: the picture, what is on now, and the programme under it. It works in
full screen, and it needs nothing but the address of the channel list of your ComedyLocal server.

- Android 7 or newer, phone or tablet, on the same network as the server.
- Turn the phone on its side, or press the button in the corner of the picture, for full screen.
  Back leaves it.
- The gear on the picture chooses the sound track; the button beside it, the subtitles.
- The sliders beside the logo open the settings, with the address of the channel list, for example
  `http://192.168.1.10:8383/playlist.m3u`. `192.168.1.10:8383` is enough.
- When the server or the network stops, the app keeps trying and goes on by itself.
- After a pause it goes on with what is on now, as a television does.

The app reads any M3U list with an XMLTV guide (`url-tvg` or `x-tvg-url`).

## Build

You need a JDK 17 or newer and the Android SDK (platform 36). Set `ANDROID_HOME`, then:

```
./gradlew :app:testDebugUnitTest :app:assembleRelease
```

The result is `app/build/outputs/apk/release/`. An APK must be signed before a phone accepts it. Put this in
`local.properties`, which is not in the repository; every line is optional:

```
playlist=http://192.168.1.10:8383/playlist.m3u
key.file=/home/me/release.jks
key.password=secret
```

`playlist` is the address the app starts with; without it, the app asks at the first start. The key is one with
the alias `comedylocal`, made with `keytool -genkeypair -keystore release.jks -alias comedylocal -keyalg RSA
-keysize 3072 -validity 18250`. Keep it: an update signed with another key cannot be installed over the old app.
