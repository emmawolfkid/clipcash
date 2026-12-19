# Protected local video delivery — SIM-05B

Application authorization runs before serving a video, including Range requests. The public metadata
endpoint never grants playback to a visitor. The Django `videos.E005` check rejects a video root under
`STATIC_ROOT`, `MEDIA_ROOT`, or a static source directory.

The web server must not publish `VIDEO_LOCAL_ROOT` through an Alias, static location, symlink, or document
root. Use a private absolute directory outside the web root, as in the existing NetPoa runbook §6a.
Keep `DJANGO_VIDEO_SENDFILE_HEADER` empty unless the host has verified protected internal delivery.

For Nginx, an optional reviewed mapping has this shape (substitute the actual private path):

```nginx
location ^~ /_clipcash_protected/ {
    internal;
    alias /home/ACCOUNT/clipcash/private/videos/;
}
```

Corresponding environment settings are `DJANGO_VIDEO_SENDFILE_HEADER=X-Accel-Redirect` and
`DJANGO_VIDEO_SENDFILE_PREFIX=/_clipcash_protected`. Django appends `/media/<filename>` only after authorization.
An external request to this internal location must return 404, including when it carries a Range header.
Do not use an ordinary public Nginx location or an Apache public Alias for protected files.

Before production acceptance, inspect the effective host configuration and symlinks, then request a known
existing file anonymously through every configured static/media/internal mapping, both normally and with
`Range: bytes=0-9`. None may return video bytes or a successful 200/206 response. Separately verify the
authorized Django route returns 206 to an activated member and denies a guest and a pending account.

This checkout cannot establish the effective production server configuration. No server configuration was
changed or deployed during SIM-05B; hosted bypass prevention remains an owner/host acceptance check.
