package comedylocal.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ParsingTest {
    private val home = "http://192.168.1.10:8383/playlist.m3u"

    @Test
    fun `the list of the server`() {
        val list = Playlist.parse(
            """
            #EXTM3U url-tvg="http://192.168.1.10:8383/epg.xml" x-tvg-url="http://192.168.1.10:8383/epg.xml"
            #EXTINF:-1 tvg-id="comedylocal" tvg-name="ComedyLocal" group-title="Comedy, local",ComedyLocal
            http://192.168.1.10:8383/live/comedylocal.ts
            #EXTINF:-1 tvg-id="comedylocal-guide" tvg-name="Guide",Guide, six hours
            http://192.168.1.10:8383/live/comedylocal-guide.ts
            """.trimIndent(), home,
        )
        assertEquals("http://192.168.1.10:8383/epg.xml", list.guide)
        assertEquals(Channel("comedylocal", "ComedyLocal", "http://192.168.1.10:8383/live/comedylocal.ts"), list.channels[0])
        assertEquals("Guide, six hours", list.channels[1].name)
    }

    @Test
    fun `other lists`() {
        val list = Playlist.parse("\uFEFF#EXTM3U x-tvg-url=\"epg.xml.gz\"\r\n#EXTINF:-1,One\r\n\r\nlive/one.ts\r\n/two.ts\r\n", home)
        assertEquals("http://192.168.1.10:8383/epg.xml.gz", list.guide)
        assertEquals(listOf("One", "two.ts"), list.channels.map { it.name })
        assertEquals("http://192.168.1.10:8383/live/one.ts", list.channels[0].url)
        assertEquals(emptyList<Channel>(), Playlist.parse("<html>\n<p>Hello</p>", home).channels)
        assertEquals(home, Playlist.parse("#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:4,\n1.ts", home).channels.single().url)
        assertEquals(emptyList<Channel>(), Playlist.parse("", home).channels)
    }

    @Test
    fun `what may be typed as an address`() {
        assertEquals(home, Playlist.address("  192.168.1.10:8383 "))
        assertEquals(home, Playlist.address("http://192.168.1.10:8383/"))
        assertEquals(home, Playlist.address(home))
        assertEquals("https://tv.lan/list?x=1", Playlist.address("https://tv.lan/list?x=1"))
        for (wrong in listOf("", "http://", "ftp://tv.lan/a", "file:///etc/hosts", "two words", "a/b:http://tv.lan/", "://", "http://tv.lan:99999/")) {
            assertNull(wrong, Playlist.address(wrong))
        }
    }

    @Test
    fun `the guide`() {
        val guide = Guide.parse(
            """
            <?xml version="1.0" encoding="UTF-8"?>
            <!DOCTYPE tv SYSTEM "xmltv.dtd">
            <tv><channel id="c"><display-name>C</display-name></channel>
              <programme start="20261230163000 +0100" stop="20261230170000 +0100" channel="c"><title>No programme</title></programme>
              <programme start="20261230160000 +0100" stop="20261230163000 +0100" channel="c">
                <title>Fish &amp; Chips | S01E02 | The Pier</title><title lang="ro">Altul</title><desc>x</desc></programme>
              <programme start="nonsense" stop="20261230163000 +0100" channel="c"><title>Bad</title></programme>
            </tv>
            """.trimIndent().byteInputStream(),
        )
        val (first, second) = guide.getValue("c")
        assertEquals(2, guide.getValue("c").size)
        assertEquals("Fish & Chips", first.name)
        assertEquals("S01E02 | The Pier", first.details)
        assertEquals("", second.details)
        assertEquals(1798642800000, first.start)
        assertEquals(500, first.progress(first.start + 15 * 60_000))
        assertEquals(second, guide.getValue("c").find { it.isOn(first.end) })
    }

    @Test
    fun times() {
        assertEquals(Guide.time("20261230150000 +0000"), Guide.time("20261230160000 +0100"))
        assertEquals(Guide.time("20261230150000 +0000"), Guide.time("20261230150000"))
        assertEquals(0, Guide.time(null))
    }
}
