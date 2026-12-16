/* claudbar-capture: one strip of Claude's window, as a gray PGM image on stdout.
 *
 *   claudbar-capture WINDOW-UUID X Y W H
 *
 * KWin renders the window by itself (ScreenShot2.CaptureWindow), so it works with the window
 * behind others, and no portal dialog is involved. KWin lets only programs named by a desktop
 * file with X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2 take such shots, so this
 * program is installed root-owned and captures nothing but Claude's windows: it asks KWin for the
 * window's class first and refuses any other window. X Y W H are in the window's own pixels.
 */
#include <gio/gio.h>
#include <gio/gunixfdlist.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int fail(const char *what) {
    fprintf(stderr, "claudbar-capture: %s\n", what);
    return 1;
}

int main(int argc, char **argv) {
    if (argc != 6)
        return fail("usage: claudbar-capture WINDOW-UUID X Y W H");
    const char *uuid = argv[1];
    int x = atoi(argv[2]), y = atoi(argv[3]), w = atoi(argv[4]), h = atoi(argv[5]);
    GError *error = NULL;
    GDBusConnection *bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, &error);
    if (!bus)
        return fail(error->message);

    /* Only Claude's windows. */
    GVariant *info = g_dbus_connection_call_sync(bus, "org.kde.KWin", "/KWin", "org.kde.KWin", "getWindowInfo",
                                                 g_variant_new("(s)", uuid), G_VARIANT_TYPE("(a{sv})"),
                                                 G_DBUS_CALL_FLAGS_NONE, 2000, NULL, &error);
    if (!info)
        return fail(error->message);
    GVariant *map = g_variant_get_child_value(info, 0);
    const char *klass = NULL, *desktop = NULL;
    g_variant_lookup(map, "resourceClass", "&s", &klass);
    g_variant_lookup(map, "desktopFile", "&s", &desktop);
    if (!(klass && strcmp(klass, "com.anthropic.Claude") == 0) && !(desktop && strcmp(desktop, "com.anthropic.Claude") == 0))
        return fail("not a Claude window");

    int pipefd[2];
    if (pipe(pipefd) != 0)
        return fail("pipe");
    GUnixFDList *fds = g_unix_fd_list_new();
    int index = g_unix_fd_list_append(fds, pipefd[1], &error);
    close(pipefd[1]);
    GVariantBuilder options;
    g_variant_builder_init(&options, G_VARIANT_TYPE("a{sv}"));
    g_variant_builder_add(&options, "{sv}", "include-decoration", g_variant_new_boolean(FALSE));
    g_variant_builder_add(&options, "{sv}", "include-cursor", g_variant_new_boolean(FALSE));
    g_variant_builder_add(&options, "{sv}", "native-resolution", g_variant_new_boolean(FALSE));
    GVariant *result = g_dbus_connection_call_with_unix_fd_list_sync(
        bus, "org.kde.KWin", "/org/kde/KWin/ScreenShot2", "org.kde.KWin.ScreenShot2", "CaptureWindow",
        g_variant_new("(sa{sv}h)", uuid, &options, index), G_VARIANT_TYPE("(a{sv})"),
        G_DBUS_CALL_FLAGS_NONE, 4000, fds, NULL, NULL, &error);
    g_object_unref(fds);
    if (!result)
        return fail(error->message);
    GVariant *res = g_variant_get_child_value(result, 0);
    guint32 width = 0, height = 0, stride = 0, format = 0;
    g_variant_lookup(res, "width", "u", &width);
    g_variant_lookup(res, "height", "u", &height);
    g_variant_lookup(res, "stride", "u", &stride);
    g_variant_lookup(res, "format", "u", &format);
    if (!width || !height || !stride)
        return fail("no image");

    /* Raw image in QImage's 32-bit formats (B G R A in memory on little-endian). */
    size_t size = (size_t)stride * height;
    unsigned char *data = malloc(size);
    size_t got = 0;
    while (got < size) {
        ssize_t n = read(pipefd[0], data + got, size - got);
        if (n <= 0)
            break;
        got += (size_t)n;
    }
    close(pipefd[0]);
    if (got < size)
        return fail("short image");

    if (x < 0) x = 0;
    if (y < 0) y = 0;
    if (x + w > (int)width) w = (int)width - x;
    if (y + h > (int)height) h = (int)height - y;
    if (w <= 0 || h <= 0)
        return fail("strip outside the window");
    printf("P5\n%d %d\n255\n", w, h);
    unsigned char *row = malloc((size_t)w);
    for (int r = 0; r < h; r++) {
        const unsigned char *p = data + (size_t)(y + r) * stride + (size_t)x * 4;
        for (int c = 0; c < w; c++, p += 4)
            row[c] = (unsigned char)((p[2] * 77 + p[1] * 150 + p[0] * 29) >> 8);
        fwrite(row, 1, (size_t)w, stdout);
    }
    fprintf(stderr, "%ux%u format %u\n", width, height, format);
    return 0;
}
