// Tells the user when ACP refused a change because this device has not signed
// in, with a link that opens the sign-in page in another tab. The page itself is
// left alone, so nothing typed into it is lost: sign in, come back, save again.
// The sentence comes from the server (app.py, _caller_refusal).

export const SIGN_IN_URL = "/login?next=/login";

const CODES = ["sign_in_needed", "no_token"];

// What to show for a refused request, or null when it is some other answer.
// `href` is null when ACP has no token to sign in with yet.
export function signInNotice(status, body) {
  if (status !== 403 || !body || !CODES.includes(body.code)) return null;
  return { text: String(body.error || ""), href: body.code === "sign_in_needed" ? SIGN_IN_URL : null };
}

// A fetch that behaves exactly like `fetchImpl`, and calls `show` with a notice
// when ACP refuses a change, or with null once a change goes through. A request
// the page makes by itself while someone is only looking passes
// `background: true` in its options, and never shows or clears the notice.
export function watchRefusals(fetchImpl, show) {
  return async (input, init) => {
    const resp = await fetchImpl(input, init);
    const method = ((init && init.method) || "GET").toUpperCase();
    const ours = typeof input === "string" && input.startsWith("/api/");
    if (!ours || method === "GET" || init.background) return resp;
    if (resp.ok) {
      show(null);
    } else if (resp.status === 403) {
      // A copy, so the caller can still read the body.
      resp.clone().json()
        .then((body) => {
          const notice = signInNotice(resp.status, body);
          if (notice) show(notice);
        })
        .catch(() => { /* not JSON, so not this refusal */ });
    }
    return resp;
  };
}
