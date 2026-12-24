const GITHUB_RELEASE_BASE =
  'https://github.com/devshub37/NoBorders/releases/latest/download';

const ALLOWED_FILES = new Map([
  [
    'NoBorders.apk',
    {
      contentType: 'application/vnd.android.package-archive',
      attachment: true,
      cacheControl: 'public, max-age=300, s-maxage=300, stale-while-revalidate=600',
    },
  ],
  [
    'NoBorders-macOS.zip',
    {
      contentType: 'application/zip',
      attachment: true,
      cacheControl: 'public, max-age=300, s-maxage=300, stale-while-revalidate=600',
    },
  ],
  [
    'NoBorders-Windows.zip',
    {
      contentType: 'application/zip',
      attachment: true,
      cacheControl: 'public, max-age=300, s-maxage=300, stale-while-revalidate=600',
    },
  ],
  [
    'NoBorders-iOS-Unsigned.ipa',
    {
      contentType: 'application/octet-stream',
      attachment: true,
      cacheControl: 'public, max-age=300, s-maxage=300, stale-while-revalidate=600',
    },
  ],
  [
    'noborders-release.json',
    {
      contentType: 'application/json; charset=utf-8',
      attachment: false,
      cacheControl: 'public, max-age=60, s-maxage=60, stale-while-revalidate=300',
    },
  ],
  [
    'noborders-altstore.json',
    {
      contentType: 'application/json; charset=utf-8',
      attachment: false,
      cacheControl: 'public, max-age=60, s-maxage=60, stale-while-revalidate=300',
    },
  ],
]);

function resolveRequestedFile(request) {
  const url = new URL(request.url);
  const queryFile = url.searchParams.get('file');
  if (queryFile) {
    return queryFile.trim();
  }
  const match = url.pathname.match(/^\/downloads\/([^/]+)$/);
  if (match) {
    return decodeURIComponent(match[1]).trim();
  }
  return '';
}

function buildUpstreamHeaders(request) {
  const headers = new Headers({
    'User-Agent': 'NoBorders-Website-Download',
  });
  for (const name of ['range', 'if-range', 'if-none-match', 'if-modified-since']) {
    const val = request.headers.get(name);
    if (val) {
      headers.set(name, val);
    }
  }
  return headers;
}

function buildResponseHeaders(filename, meta, upstreamHeaders) {
  const headers = new Headers();
  headers.set('Content-Type', meta.contentType);
  if (meta.attachment) {
    headers.set('Content-Disposition', `attachment; filename="${filename}"`);
    headers.set('Accept-Ranges', 'bytes');
  } else {
    headers.set('Content-Disposition', 'inline');
    headers.set('Access-Control-Allow-Origin', '*');
  }
  headers.set('Cache-Control', meta.cacheControl);
  headers.set('X-Content-Type-Options', 'nosniff');

  const hasContentEncoding = Boolean(upstreamHeaders.get('content-encoding'));
  for (const name of ['content-length', 'content-range', 'etag', 'last-modified']) {
    if (name === 'content-length' && hasContentEncoding) {
      continue;
    }
    const val = upstreamHeaders.get(name);
    if (val) {
      headers.set(name, val);
    }
  }
  return headers;
}

async function handleDownload(request, method) {
  const filename = resolveRequestedFile(request);
  const meta = ALLOWED_FILES.get(filename);
  if (!meta) {
    return new Response('File not found', {
      status: 404,
      headers: {
        'Content-Type': 'text/plain; charset=utf-8',
        'X-Content-Type-Options': 'nosniff',
      },
    });
  }

  const upstreamUrl = `${GITHUB_RELEASE_BASE}/${encodeURIComponent(filename)}`;
  if (meta.attachment) {
    return new Response(null, {
      status: 302,
      headers: {
        Location: upstreamUrl,
        'Cache-Control': meta.cacheControl,
        'X-Content-Type-Options': 'nosniff',
      },
    });
  }

  const upstreamHeaders = buildUpstreamHeaders(request);

  let upstream;
  try {
    upstream = await fetch(upstreamUrl, {
      method,
      headers: upstreamHeaders,
      redirect: 'follow',
      signal: request.signal,
    });
    if (method === 'HEAD' && (upstream.status === 405 || upstream.status === 501)) {
      upstream = await fetch(upstreamUrl, {
        method: 'GET',
        headers: upstreamHeaders,
        redirect: 'follow',
        signal: request.signal,
      });
    }
  } catch (err) {
    if (err && err.name === 'AbortError') {
      return new Response(null, { status: 499 });
    }
    return new Response('Download upstream unavailable', {
      status: 502,
      headers: {
        'Content-Type': 'text/plain; charset=utf-8',
        'X-Content-Type-Options': 'nosniff',
      },
    });
  }

  if (upstream.status === 304) {
    return new Response(null, {
      status: 304,
      headers: buildResponseHeaders(filename, meta, upstream.headers),
    });
  }

  if (!upstream.ok && upstream.status !== 206) {
    return new Response(`Upstream returned ${upstream.status}`, {
      status: upstream.status === 404 ? 404 : 502,
      headers: {
        'Content-Type': 'text/plain; charset=utf-8',
        'X-Content-Type-Options': 'nosniff',
      },
    });
  }

  const headers = buildResponseHeaders(filename, meta, upstream.headers);
  if (method === 'HEAD') {
    if (upstream.body) {
      await upstream.body.cancel().catch(() => {});
    }
    return new Response(null, {
      status: upstream.status,
      headers,
    });
  }

  return new Response(upstream.body, {
    status: upstream.status,
    headers,
  });
}

export async function GET(request) {
  return handleDownload(request, 'GET');
}

export async function HEAD(request) {
  return handleDownload(request, 'HEAD');
}
