// The /users page's pure helpers: what each table cell and the status line should hold,
// built from GET /api/users's JSON. The page writes these with textContent and DOM
// properties, never as HTML, so user data can't inject markup or break an attribute.

const PHOTO_SIZE = 32;
const PHOTO_STYLE = "border-radius:50%;object-fit:cover;display:block";
const NONE = "—";

/** The photo cell: a small round icon, or a dash when the user has no photo. */
export function photoCell(user) {
  if (!user.photo) {
    return { text: NONE };
  }
  return {
    image: {
      src: user.photo,
      alt: user.name,
      width: PHOTO_SIZE,
      height: PHOTO_SIZE,
      referrerPolicy: "no-referrer",
      style: PHOTO_STYLE,
    },
  };
}

/** The row's cells in column order: #, Photo, Name, Email(s), Address(es). */
export function rowCells(user, index) {
  return [
    { text: String(index + 1) },
    photoCell(user),
    { text: user.name },
    { text: (user.emails || []).join(", ") },
    { text: (user.addresses || []).join(", ") || NONE },
  ];
}

/** The line above the table for a successful /api/users answer. */
export function statusText(body) {
  const which = body.active_only ? "active accounts" : "entries";
  return `${body.count} ${which} — source: ${body.source}`;
}

/** The line shown when /api/users refuses (403), with each API's reason it gave. */
export function failureText(body) {
  const reasons = [
    body.people_api_error && `People API error: ${body.people_api_error}`,
    body.admin_sdk_error && `Admin SDK error: ${body.admin_sdk_error}`,
  ].filter(Boolean);
  return [`Access denied: ${body.detail}`, ...reasons].join(" — ");
}

/** The /api/users URL for the page's own address (passes active_only=true through). */
export function apiUrl(pageSearch) {
  const activeOnly = new URLSearchParams(pageSearch).get("active_only") === "true";
  return activeOnly ? "/api/users?active_only=true" : "/api/users";
}

/** The link that switches between all accounts and only active ones. */
export function switchLink(pageSearch) {
  const activeOnly = new URLSearchParams(pageSearch).get("active_only") === "true";
  return activeOnly
    ? { href: "/users", text: "Show all accounts" }
    : { href: "/users?active_only=true", text: "Show only active accounts" };
}
