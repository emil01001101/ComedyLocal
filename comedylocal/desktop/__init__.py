"""An app with a window and a tray icon to look after the channel, on Windows and on Linux desktops,
and the Windows service that is the channel there. On Linux, systemd does that part.

``runner``, ``form``, ``status``, ``places``, ``changes`` and ``channel_api`` work on every system,
so they can be tested everywhere. ``service``, ``control``, ``admin`` and ``shares`` need Windows;
``app``, ``window``, ``pages``, ``widgets`` and ``theme`` need Qt, and reach the system only through
``backend``, which for Linux is in ``linux``.
"""
