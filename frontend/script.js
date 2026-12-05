/*
 * Nutritional Insights Dashboard, Phase 3 frontend.
 *
 * Phase 2: charts drawn from GET /api/insights (Habin).
 * Phase 3 (Ahmed): login/register screen, GitHub login, token handling,
 * user name + Logout in the header, and recipe search with pagination.
 *
 * Login flow:
 *   1. The user logs in or registers (POST /api/auth/login or /api/auth/register),
 *      or clicks "Login with GitHub" (GET /api/auth/github/login).
 *   2. The API gives back a signed token (JWT). GitHub logins come back to this
 *      page with #token=... in the URL, which we read and then remove from the URL.
 *   3. The token is kept in sessionStorage and sent on every API call as
 *      "Authorization: Bearer <token>".
 *   4. If the API ever answers 401, the token is cleared and the login screen shows.
 */

// Single source of truth for the backend. Change this one line if it moves.
const API_ROOT = "https://diet-insights-ahmed01.azurewebsites.net/api";

const TOKEN_KEY = "nutrition_token";

let barChart = null;
let scatterChart = null;
let pieChart = null;

// ---------------------------------------------------------------- elements

const $ = id => document.getElementById(id);

const authView = $("authView");
const dashboardView = $("dashboardView");
const userBar = $("userBar");
const userName = $("userName");
const logoutBtn = $("logoutBtn");

const loginTab = $("loginTab");
const registerTab = $("registerTab");
const authTitle = $("authTitle");
const authForm = $("authForm");
const nameField = $("nameField");
const authName = $("authName");
const authEmail = $("authEmail");
const authPassword = $("authPassword");
const authSubmit = $("authSubmit");
const authMessage = $("authMessage");
const githubBtn = $("githubBtn");

const dietFilter = $("dietFilter");
const refreshBtn = $("refreshBtn");
const loadingStatus = $("loadingStatus");
const executionTime = $("executionTime");
const processedAt = $("processedAt");
const cacheSource = $("cacheSource");

const recipeSearch = $("recipeSearch");
const recipeDiet = $("recipeDiet");
const pageSize = $("pageSize");
const recipeStatus = $("recipeStatus");
const recipeRows = $("recipeRows");
const prevPage = $("prevPage");
const nextPage = $("nextPage");
const pageInfo = $("pageInfo");

// ---------------------------------------------------------------- token + API helpers

function getToken() {
    try {
        return sessionStorage.getItem(TOKEN_KEY);
    } catch {
        return null;
    }
}

function saveToken(token) {
    try {
        sessionStorage.setItem(TOKEN_KEY, token);
    } catch {
        // Storage blocked (private mode etc.): the session just won't survive a reload.
    }
}

function clearToken() {
    try {
        sessionStorage.removeItem(TOKEN_KEY);
    } catch {
        // nothing to clear
    }
}

class AuthError extends Error {}

// Every API call goes through here so the token is always attached and a 401
// always sends the user back to the login screen.
async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    const token = getToken();

    if (token) {
        headers.Authorization = `Bearer ${token}`;
    }
    if (options.body) {
        headers["Content-Type"] = "application/json";
    }

    const response = await fetch(`${API_ROOT}${path}`, { ...options, headers });

    let data = null;
    try {
        data = await response.json();
    } catch {
        data = null;
    }

    if (response.status === 401 && token) {
        logout("Your session expired. Please log in again.");
        throw new AuthError("Login required");
    }

    if (!response.ok) {
        throw new Error(data?.error || `HTTP ${response.status}`);
    }

    return data;
}

// ---------------------------------------------------------------- login / register screen

let authMode = "login";

function setAuthMode(mode) {
    authMode = mode;
    const isRegister = mode === "register";

    loginTab.classList.toggle("active", !isRegister);
    registerTab.classList.toggle("active", isRegister);
    authTitle.textContent = isRegister ? "Create an account" : "Login";
    authSubmit.textContent = isRegister ? "Register" : "Login";
    nameField.hidden = !isRegister;
    authPassword.autocomplete = isRegister ? "new-password" : "current-password";
    showAuthMessage("");
}

function showAuthMessage(text, isError = true) {
    authMessage.textContent = text;
    authMessage.classList.toggle("success", !isError);
}

function showLogin(message = "") {
    dashboardView.hidden = true;
    userBar.hidden = true;
    authView.hidden = false;
    destroyCharts();
    showAuthMessage(message);
}

function showDashboard(user) {
    authView.hidden = true;
    dashboardView.hidden = false;
    userBar.hidden = false;
    userName.textContent = user.name || user.email || "Signed in";
    userName.title = user.email ? `${user.email} (${user.provider})` : "";

    loadDashboard();
    loadRecipes(1);
}

function logout(message = "") {
    clearToken();
    showLogin(message);
}

authForm.addEventListener("submit", async event => {
    event.preventDefault();

    const email = authEmail.value.trim();
    const password = authPassword.value;
    const name = authName.value.trim();

    if (authMode === "register" && !name) {
        return showAuthMessage("Please enter your name.");
    }
    if (!email || !password) {
        return showAuthMessage("Please enter your email and password.");
    }
    if (authMode === "register" && password.length < 8) {
        return showAuthMessage("Password must be at least 8 characters.");
    }

    authSubmit.disabled = true;
    showAuthMessage(authMode === "register" ? "Creating your account..." : "Logging in...", false);

    try {
        const body = authMode === "register" ? { name, email, password } : { email, password };
        const data = await api(`/auth/${authMode}`, {
            method: "POST",
            body: JSON.stringify(body)
        });

        saveToken(data.token);
        authPassword.value = "";
        showDashboard(data.user);
    } catch (error) {
        showAuthMessage(error.message || "Something went wrong. Please try again.");
    } finally {
        authSubmit.disabled = false;
    }
});

loginTab.addEventListener("click", () => setAuthMode("login"));
registerTab.addEventListener("click", () => setAuthMode("register"));

// GitHub OAuth: the backend sends the browser to GitHub, then back here with #token=...
githubBtn.addEventListener("click", () => {
    window.location.href = `${API_ROOT}/auth/github/login`;
});

logoutBtn.addEventListener("click", () => logout("You have been logged out."));

// Reads #token=... or #error=... left in the URL by the GitHub login, then
// removes it so the token is not left in the address bar or browser history.
function readLoginFromUrl() {
    if (!window.location.hash) return null;

    const params = new URLSearchParams(window.location.hash.slice(1));
    const token = params.get("token");
    const error = params.get("error");

    if (token || error) {
        history.replaceState(null, "", window.location.pathname + window.location.search);
    }
    if (token) saveToken(token);

    return error ? "GitHub login failed. Please try again." : null;
}

// On page load: use the saved (or just received) token if the API accepts it,
// otherwise show the login screen. The dashboard is never shown without a valid token.
async function start() {
    const githubError = readLoginFromUrl();

    if (!getToken()) {
        return showLogin(githubError || "");
    }

    try {
        const user = await api("/auth/me");
        showDashboard(user);
    } catch (error) {
        if (!(error instanceof AuthError)) {
            clearToken();
            showLogin("Could not reach the server. Please try again.");
        }
    }
}

// ---------------------------------------------------------------- charts (Phase 2)

const dietNames = {
    all: "All Diets",
    dash: "DASH",
    keto: "Keto",
    mediterranean: "Mediterranean",
    paleo: "Paleo",
    vegan: "Vegan"
};

const dietColors = {
    dash: "#2563eb",
    keto: "#f59e0b",
    mediterranean: "#10b981",
    paleo: "#8b5cf6",
    vegan: "#ef4444"
};

function normalizeDiets(diets) {
    if (Array.isArray(diets)) {
        return diets;
    }

    if (diets && typeof diets === "object") {
        return Object.entries(diets).map(([name, values]) => ({
            diet: name,
            ...values
        }));
    }

    return [];
}

function getDietName(item) {
    return String(
        item.diet ?? item.diet_type ?? item.name ?? ""
    ).toLowerCase();
}

function getNumber(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number : 0;
}

function formatProcessedAt(value) {
    if (!value) return null;

    const date = new Date(value);

    return Number.isNaN(date.getTime())
        ? String(value)
        : date.toLocaleString();
}

function destroyCharts() {
    if (barChart) barChart.destroy();
    if (scatterChart) scatterChart.destroy();
    if (pieChart) pieChart.destroy();

    barChart = null;
    scatterChart = null;
    pieChart = null;
}

function renderBarChart(diets) {
    const labels = diets.map(item =>
        dietNames[getDietName(item)] ??
        getDietName(item)
    );

    barChart = new Chart(
        document.getElementById("barChart"),
        {
            type: "bar",
            data: {
                labels,
                datasets: [
                    {
                        label: "Protein (g)",
                        data: diets.map(item =>
                            getNumber(
                                item.avg_protein ?? item.avg_protein_g
                            )
                        ),
                        backgroundColor: "#2563eb"
                    },
                    {
                        label: "Carbs (g)",
                        data: diets.map(item =>
                            getNumber(
                                item.avg_carbs ?? item.avg_carbs_g
                            )
                        ),
                        backgroundColor: "#10b981"
                    },
                    {
                        label: "Fat (g)",
                        data: diets.map(item =>
                            getNumber(
                                item.avg_fat ?? item.avg_fat_g
                            )
                        ),
                        backgroundColor: "#f59e0b"
                    }
                ]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: {
                        position: "bottom"
                    }
                },
                scales: {
                    y: {
                        beginAtZero: true,
                        title: {
                            display: true,
                            text: "Average Nutrients (g)"
                        }
                    }
                }
            }
        }
    );
}

function renderPieChart(diets) {
    pieChart = new Chart(
        document.getElementById("pieChart"),
        {
            type: "pie",
            data: {
                labels: diets.map(item =>
                    dietNames[getDietName(item)] ??
                    getDietName(item)
                ),
                datasets: [{
                    label: "Recipe Count",
                    data: diets.map(item =>
                        getNumber(item.recipe_count)
                    ),
                    backgroundColor: diets.map(item =>
                        dietColors[getDietName(item)] ?? "#64748b"
                    )
                }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: {
                        position: "bottom"
                    }
                }
            }
        }
    );
}

function normalizeRecipes(recipes) {
    if (Array.isArray(recipes)) {
        return recipes;
    }

    if (recipes && typeof recipes === "object") {
        return Object.entries(recipes).flatMap(
            ([diet, items]) =>
                Array.isArray(items)
                    ? items.map(item => ({ diet, ...item }))
                    : []
        );
    }

    return [];
}

function renderScatterChart(recipes) {
    const points = recipes.map(recipe => ({
        x: getNumber(recipe.protein_g),
        y: getNumber(recipe.carbs_g)
    }));

    scatterChart = new Chart(
        document.getElementById("scatterChart"),
        {
            type: "scatter",
            data: {
                datasets: [{
                    label: "Top Protein Recipes",
                    data: points,
                    backgroundColor: "#8b5cf6",
                    pointRadius: 6
                }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: {
                        position: "bottom"
                    }
                },
                scales: {
                    x: {
                        title: {
                            display: true,
                            text: "Protein (g)"
                        }
                    },
                    y: {
                        title: {
                            display: true,
                            text: "Carbs (g)"
                        }
                    }
                }
            }
        }
    );
}


async function loadDashboard() {
    const selectedDiet = dietFilter.value;

    refreshBtn.disabled = true;
    loadingStatus.classList.remove("status-error");
    loadingStatus.textContent = "Loading data... (first load can take up to 20s)";
    executionTime.textContent = "Execution Time: --";
    processedAt.textContent = "Data last processed: --";
    cacheSource.textContent = "Data source: --";

    try {
        const data = await api(`/insights?diet=${encodeURIComponent(selectedDiet)}`);

        if (!data || !data.diets) {
            throw new Error("Unexpected API response format");
        }

        let diets = normalizeDiets(data.diets);
        let recipes = normalizeRecipes(data.top_protein_recipes);

        if (selectedDiet !== "all") {
            diets = diets.filter(item => getDietName(item) === selectedDiet);
            recipes = recipes.filter(item => !item.diet && !item.diet_type
                ? true
                : getDietName(item) === selectedDiet);
        }

        destroyCharts();
        renderBarChart(diets);
        renderScatterChart(recipes);
        renderPieChart(diets);

        const meta = data.metadata || {};
        executionTime.textContent = meta.execution_time_ms != null
            ? `Execution Time: ${meta.execution_time_ms} ms`
            : "Execution Time: Not available";

        const processed = formatProcessedAt(meta.processed_at);
        processedAt.textContent = processed
            ? `Data last processed: ${processed}`
            : "Data last processed: Not available";

        // Shows the reviewer that charts come from the cache, not a recalculation.
        cacheSource.textContent = meta.source
            ? `Data source: ${meta.source}${meta.cache_hit ? " (cached)" : ""}`
            : "Data source: Not available";

        loadingStatus.textContent = diets.length > 0
            ? "Data loaded successfully."
            : "No data found for the selected diet.";
    } catch (error) {
        if (error instanceof AuthError) return;

        console.error("Dashboard error (may be CORS or the API being unreachable):", error);
        loadingStatus.classList.add("status-error");
        loadingStatus.textContent = `Failed to load data: ${error.message}`;
        destroyCharts();
    } finally {
        refreshBtn.disabled = false;
    }
}

dietFilter.addEventListener("change", loadDashboard);
refreshBtn.addEventListener("click", loadDashboard);

// ---------------------------------------------------------------- recipe search + pagination

let currentPage = 1;
let totalPages = 0;
let recipeRequest = 0; // ignores answers to older searches that arrive late

function formatGrams(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number.toFixed(1) : "--";
}

function renderRecipeRows(items) {
    recipeRows.replaceChildren();

    if (items.length === 0) {
        const row = recipeRows.insertRow();
        const cell = row.insertCell();
        cell.colSpan = 6;
        cell.className = "empty";
        cell.textContent = "No recipes match your search.";
        return;
    }

    // textContent (not innerHTML) so recipe names from the dataset can't inject HTML.
    for (const item of items) {
        const row = recipeRows.insertRow();
        row.insertCell().textContent = item.recipe ?? "";
        row.insertCell().textContent = dietNames[item.diet_type] ?? item.diet_type ?? "";
        row.insertCell().textContent = item.cuisine ?? "";

        for (const value of [item.protein_g, item.carbs_g, item.fat_g]) {
            const cell = row.insertCell();
            cell.className = "num";
            cell.textContent = formatGrams(value);
        }
    }
}

function updatePager(page, pages, total) {
    currentPage = page;
    totalPages = pages;
    pageInfo.textContent = pages > 0 ? `Page ${page} of ${pages}` : "Page 0 of 0";
    prevPage.disabled = page <= 1;
    nextPage.disabled = page >= pages;
    recipeStatus.textContent = `${total.toLocaleString()} recipe${total === 1 ? "" : "s"} found`;
}

async function loadRecipes(page = 1) {
    const request = ++recipeRequest;

    const params = new URLSearchParams({
        diet: recipeDiet.value,
        page: String(page),
        page_size: pageSize.value
    });
    const keyword = recipeSearch.value.trim();
    if (keyword) params.set("q", keyword);

    prevPage.disabled = true;
    nextPage.disabled = true;
    recipeStatus.classList.remove("status-error");
    recipeStatus.textContent = "Loading recipes...";

    try {
        const data = await api(`/recipes?${params}`);
        if (request !== recipeRequest) return;

        renderRecipeRows(data.items || []);
        updatePager(data.page, data.total_pages, data.total);
    } catch (error) {
        if (error instanceof AuthError || request !== recipeRequest) return;

        recipeRows.replaceChildren();
        recipeStatus.classList.add("status-error");
        recipeStatus.textContent = `Failed to load recipes: ${error.message}`;
        pageInfo.textContent = "Page --";
    }
}

// Wait until the user stops typing for 300 ms before searching, so we don't
// send one request per keystroke.
let searchTimer = null;
recipeSearch.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadRecipes(1), 300);
});

recipeDiet.addEventListener("change", () => loadRecipes(1));
pageSize.addEventListener("change", () => loadRecipes(1));
prevPage.addEventListener("click", () => loadRecipes(currentPage - 1));
nextPage.addEventListener("click", () => loadRecipes(currentPage + 1));

// ---------------------------------------------------------------- go

start();
