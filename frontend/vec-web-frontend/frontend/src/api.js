/**
 * HTTP client for the Django backend.
 * IDEA.html runs inside an iframe and reaches this instance as window.parent.ideaApi.
 *
 * VITE_API_BASE_URL can override the production backend origin.
 * VITE_API_BASE can override the full API base for existing deployments.
 * Development defaults to /api, proxied to Django by `npm run dev`.
 */
const configuredOrigin = import.meta.env.VITE_API_BASE_URL?.trim().replace(/\/+$/, "");
const configuredBase = import.meta.env.VITE_API_BASE?.trim().replace(/\/+$/, "");
const API_ORIGIN = configuredOrigin?.replace(/\/api$/i, "");
const BASE = (
  configuredOrigin
    ? `${API_ORIGIN}/api`
    : configuredBase || (import.meta.env.PROD
      ? "https://node-try-2.onrender.com/api"
      : "/api")
).replace(/\/+$/, "");
// Kept per tab, so different accounts can be open side by side.
const TOKEN_KEY = "ideaAuthToken";

try { localStorage.removeItem(TOKEN_KEY); } catch { /* old shared login; nothing to clear */ }

function readToken() {
  try { return sessionStorage.getItem(TOKEN_KEY); } catch { return null; }
}

let token = readToken();

function setToken(value) {
  token = value || null;
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch { /* storage unavailable: the session lasts until reload */ }
}

function fail(message, status = 0) {
  return Object.assign(new Error(message), { status });
}

async function send(method, path, body) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  // The iframe has its own FormData class, so instanceof would not match here.
  const isForm = typeof body?.append === "function";
  if (body && !isForm) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(BASE + path, {
      method, headers, credentials: "omit", cache: "no-store",
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined
    });
  } catch {
    throw fail("Cannot reach the server. Check your connection and try again.");
  }
  if (response.ok) return response;
  const data = await response.json().catch(() => ({}));
  const details = Object.values(data.errors || {}).flat().join(" ");
  throw fail(details || data.message || data.error || `The server could not complete this request (${response.status}).`, response.status);
}

async function json(method, path, body) {
  const response = await send(method, path, body);
  try { return await response.json(); }
  catch { throw fail("The backend API was not found at this address."); }
}

async function signIn(path, payload) {
  setToken(null);
  const data = await json("POST", path, payload);
  if (!data.token) throw fail("The server did not return a session.");
  setToken(data.token);
}

const api = {
  hasToken: () => Boolean(token),
  clearToken: () => setToken(null),
  register: payload => signIn("/auth/register/", payload),
  login: (email, password) => signIn("/auth/login/", { email, password }),
  async logout() {
    const done = json("POST", "/auth/logout/", {}).catch(() => {});
    setToken(null);
    await done;
  },
  request: (method, path, body) => json(method, `/portal${path}`, body),
  /** Paths come from the API and already start with /portal. */
  file: async path => (await send("GET", path)).blob(),
  // Dedicated portal methods
  getState: () => json("GET", "/portal/state/"),
  getStudents: (params = {}) => {
    const q = new URLSearchParams(params).toString();
    return json("GET", "/portal/students/" + (q ? `?${q}` : ""));
  },
  getStudentsDirectory: async (params = {}) => {
    const q = new URLSearchParams(params).toString();
    const res = await json("GET", "/portal/students/" + (q ? `?${q}` : ""));
    return {
      teams: res.teams_directory || res.teamsDirectory || res.teams || [],
      unassigned: res.unassigned_students || res.unassignedStudents || res.unassigned || [],
      students: res.students || [],
      stats: res.stats || {}
    };
  },
  getStudentDetail: idOrEmail => json("GET", `/portal/students/${typeof idOrEmail === 'number' ? idOrEmail : encodeURIComponent(idOrEmail)}/`),
  getTeacherActivity: (type = "all") => json("GET", `/portal/teacher/activity/${type ? `?type=${encodeURIComponent(type)}` : ""}`),
  // Dedicated Queries & Questions APIs
  getTeachers: () => json("GET", "/portal/teachers/"),
  getQueries: () => json("GET", "/portal/queries/").catch(() => json("GET", "/queries/")),
  askQuestion: payload => json("POST", "/portal/queries/", payload),
  askQuery: payload => json("POST", "/portal/queries/", payload),
  editQuestion: (id, payload) => json("PATCH", `/portal/queries/${id}/`, payload),
  editQuery: (id, payload) => json("PATCH", `/portal/queries/${id}/`, payload),
  deleteQuestion: id => json("DELETE", `/portal/queries/${id}/`, {}),
  deleteQuery: id => json("DELETE", `/portal/queries/${id}/`, {}),
  answerQuestion: (id, payload) => json("POST", `/portal/queries/${id}/answer/`, payload),
  answerQuery: (id, payload) => json("POST", `/portal/queries/${id}/answer/`, payload),
  reviewProject: (id, payload) => json("POST", `/portal/projects/${id}/review/`, payload),
  answerQuery: (id, payload) => json("POST", `/portal/queries/${id}/answer/`, payload),
  uploadTopics: formData => json("POST", "/portal/topics/upload/", formData),
  readNotifications: () => json("POST", "/portal/notifications/read/", {}),
  getChatUnread: () => json("GET", "/portal/chat/unread/"),
  getUnreadChat: () => json("GET", "/portal/chat/unread/"),
  getTeamChat: teamId => json("GET", `/portal/chat/team/${teamId}/`),
  sendTeamChat: (teamId, payload) => json("POST", `/portal/chat/team/${teamId}/`, payload),
  markTeamChatRead: teamId => json("POST", `/portal/chat/team/${teamId}/read/`),
  getDirectChat: peerId => json("GET", `/portal/chat/direct/${peerId}/`),
  sendDirectChat: (peerId, payload) => json("POST", `/portal/chat/direct/${peerId}/`, payload),
  markDirectChatRead: peerId => json("POST", `/portal/chat/direct/${peerId}/read/`),
  // Project & Submission APIs
  createProject: formData => json("POST", "/portal/projects/", formData),
  editProject: (id, payload) => json("POST", `/portal/projects/${id}/edit/`, payload),
  deleteProject: id => json("POST", `/portal/projects/${id}/delete/`, {}),
  setProjectProgress: (id, progress) => json("POST", `/portal/projects/${id}/progress/`, { progress }),
  attachProjectFile: (id, formData) => json("POST", `/portal/projects/${id}/file/`, formData),
  removeProjectFile: id => json("POST", `/portal/projects/${id}/file/delete/`, {}),
  shareProject: (id, teamId) => json("POST", `/portal/projects/${id}/share/`, { team_id: teamId }),
  selectTopic: caseCode => json("POST", "/portal/topics/select/", { case: caseCode })
};

window.ideaApi = api;

export default api;
