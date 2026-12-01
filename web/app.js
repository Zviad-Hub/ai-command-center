(() => {
  "use strict";

  const state = {
    accessToken: null,
    refreshToken: null,
    refreshPromise: null,
    organizations: [],
    organizationId: null,
    pollHandle: null,
    authMode: "login",
    loadingTasks: false,
    loadingUsage: false,
    loadingSubscription: false,
    loadingPreferences: false,
    taskSubmissionKey: null,
    taskSubmissionFingerprint: null,
  };

  const SESSION_STORAGE_KEY = "ai-command-center-session";

  const $ = (id) => document.getElementById(id);
  const authPanel = $("auth-panel");
  const appPanel = $("app-panel");
  const authMessage = $("auth-message");
  const taskMessage = $("task-message");
  const globalMessage = $("global-message");

  function showMessage(target, message, isError = false) {
    target.textContent = message || "";
    target.classList.toggle("error", Boolean(isError));
  }

  function showGlobal(message, isError = false) {
    showMessage(globalMessage, message, isError);
  }

  function setSession(session) {
    state.accessToken = session.access_token;
    state.refreshToken = session.refresh_token;
    try {
      localStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify({
        access_token: state.accessToken,
        refresh_token: state.refreshToken,
      }));
    } catch {
      // Keep the in-memory session if browser storage is unavailable.
    }
  }

  async function restoreSavedSession() {
    let saved = null;
    try {
      saved = JSON.parse(localStorage.getItem(SESSION_STORAGE_KEY) || "null");
    } catch {
      localStorage.removeItem(SESSION_STORAGE_KEY);
    }
    if (!saved?.refresh_token) return false;

    setSession(saved);
    const refreshed = await refreshAccessToken();
    if (!refreshed) {
      clearSession();
      showMessage(authMessage, "შენახული სესია ვადაგასულია. ხელახლა შედი სისტემაში.");
      return false;
    }
    try {
      await enterWorkspace({ access_token: state.accessToken, refresh_token: state.refreshToken });
      showGlobal("სესია აღდგა — სისტემაში ხელახლა შესვლა არ გჭირდება.");
      return true;
    } catch {
      clearSession();
      showMessage(authMessage, "სესიის აღდგენა ვერ მოხერხდა. ხელახლა შედი სისტემაში.", true);
      return false;
    }
  }

  function clearSession() {
    state.accessToken = null;
    state.refreshToken = null;
    try { localStorage.removeItem(SESSION_STORAGE_KEY); } catch { /* storage unavailable */ }
    state.organizations = [];
    state.organizationId = null;
    stopPolling();
    appPanel.classList.add("hidden");
    authPanel.classList.remove("hidden");
    $("logout-button").classList.add("hidden");
    $("auth-password").value = "";
    $("tasks-list").replaceChildren();
    $("usage-summary").replaceChildren();
    $("subscription-summary").replaceChildren();
    $("plan-actions").replaceChildren();
    $("auth-form").classList.remove("hidden");
    $("auth-switch").parentElement.classList.remove("hidden");
    $("forgot-password").classList.remove("hidden");
    $("password-reset-form").classList.add("hidden");
    $("reset-password").value = "";
    $("reset-password-confirm").value = "";
    showMessage(authMessage, "სესია დასრულდა. ხელახლა შედი სისტემაში.");
  }

  async function refreshAccessToken() {
    if (!state.refreshToken) return false;
    if (state.refreshPromise) return state.refreshPromise;

    const refreshToken = state.refreshToken;
    const pending = (async () => {
      try {
        const response = await fetch("/v1/auth/refresh", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: refreshToken }),
        });
        if (!response.ok) return false;
        const payload = await response.json();
        if (!payload.session || state.refreshToken !== refreshToken) return false;
        setSession(payload.session);
        return true;
      } catch {
        return false;
      }
    })();

    state.refreshPromise = pending;
    try {
      return await pending;
    } finally {
      if (state.refreshPromise === pending) state.refreshPromise = null;
    }
  }

  async function apiRequest(path, options = {}, allowRefresh = true) {
    const headers = new Headers(options.headers || {});
    if (state.accessToken) headers.set("Authorization", `Bearer ${state.accessToken}`);
    if (options.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }

    let response;
    try {
      response = await fetch(path, { ...options, headers });
    } catch {
      throw new Error("სერვერთან კავშირი ვერ დამყარდა. სცადე ხელახლა.");
    }

    if (response.status === 401 && allowRefresh && state.accessToken && state.refreshToken) {
      const refreshed = await refreshAccessToken();
      if (refreshed) return apiRequest(path, options, false);
      clearSession();
      throw new Error("სესია ვადაგასულია. ხელახლა შედი სისტემაში.");
    }

    if (response.status === 204) return null;
    let payload = null;
    try { payload = await response.json(); } catch { /* handled below */ }
    if (!response.ok) {
      const detail = typeof payload?.detail === "string"
        ? payload.detail
        : response.status === 404
          ? "მოთხოვნილი ჩანაწერი ვერ მოიძებნა."
          : "მოთხოვნა ვერ შესრულდა. სცადე ხელახლა.";
      throw new Error(detail);
    }
    return payload;
  }

  function setAuthMode(mode) {
    state.authMode = mode;
    const registering = mode === "register";
    const recovering = mode === "recover";
    $("auth-form").classList.remove("hidden");
    $("password-reset-form").classList.add("hidden");
    $("auth-switch").parentElement.classList.remove("hidden");
    $("forgot-password").classList.toggle("hidden", registering || recovering);
    $("auth-title").textContent = registering
      ? "ანგარიშის შექმნა"
      : recovering ? "პაროლის აღდგენა" : "სისტემაში შესვლა";
    $("auth-description").textContent = registering
      ? "შექმენი ანგარიში და დაიწყე შენი AI გუნდის მართვა."
      : recovering
        ? "მიუთითე ელფოსტა და გამოგიგზავნით აღდგენის ბმულს."
        : "შედი ანგარიშზე და გააგრძელე მუშაობა.";
    $("auth-submit").textContent = registering
      ? "რეგისტრაცია"
      : recovering ? "ბმულის გაგზავნა" : "შესვლა";
    $("auth-password-label").classList.toggle("hidden", recovering);
    $("auth-password").classList.toggle("hidden", recovering);
    $("auth-password").required = !recovering;
    $("auth-password").autocomplete = registering ? "new-password" : "current-password";
    if (recovering) $("auth-password").value = "";
    $("auth-switch-copy").textContent = registering || recovering
      ? "უკვე გაქვს ანგარიში?" : "არ გაქვს ანგარიში?";
    $("auth-switch").textContent = registering || recovering ? "შესვლა" : "რეგისტრაცია";
    showMessage(authMessage, "");
  }

  async function enterWorkspace(session) {
    setSession(session);
    const identity = await apiRequest("/v1/me");
    authPanel.classList.add("hidden");
    appPanel.classList.remove("hidden");
    $("logout-button").classList.remove("hidden");
    showGlobal("სისტემაში წარმატებით შეხვედი.");
    try {
      await loadOrganizations();
    } catch (error) {
      showGlobal(error.message, true);
    }
    if (state.pollHandle) stopPolling();
    state.pollHandle = window.setInterval(() => {
      if (state.organizationId && !state.loadingTasks) loadTasks(true);
    }, 5000);
    return identity;
  }

  async function loadOrganizations() {
    const payload = await apiRequest("/v1/organizations");
    state.organizations = Array.isArray(payload.organizations) ? payload.organizations : [];
    const select = $("organization-select");
    select.replaceChildren();

    if (!state.organizations.length) {
      state.organizationId = null;
      $("create-org-panel").classList.remove("hidden");
      $("workspace").classList.add("hidden");
      const option = document.createElement("option");
      option.textContent = "ორგანიზაცია ჯერ არ გაქვს";
      option.value = "";
      select.append(option);
      return;
    }

    $("create-org-panel").classList.add("hidden");
    $("workspace").classList.remove("hidden");
    for (const organization of state.organizations) {
      const option = document.createElement("option");
      option.value = organization.id;
      option.textContent = organization.name;
      select.append(option);
    }

    const selected = state.organizations.find(item => item.id === state.organizationId);
    state.organizationId = selected ? selected.id : state.organizations[0].id;
    select.value = state.organizationId;
    await loadTasks();
    await loadPreferences();
  }

  const departmentNames = {
    media: "მედია",
    tenders: "ტენდერები",
    finance: "ფინანსები",
    business: "ბიზნესი",
    pentester: "პენტესტი",
    technical: "ტექნიკური",
    audit: "აუდიტი",
  };

  const statusNames = {
    submitted: "მიღებულია",
    queued: "რიგშია",
    running: "მუშავდება",
    completed: "დასრულებულია",
    failed: "შეცდომა",
    cancelled: "გაუქმებულია",
  };

  function createTaskCard(task) {
    const card = document.createElement("article");
    card.className = "task-card";

    const top = document.createElement("div");
    top.className = "task-card-top";

    const info = document.createElement("div");
    const title = document.createElement("h3");
    title.textContent = task.title || "უსათაურო დავალება";
    const meta = document.createElement("p");
    meta.className = "task-meta";
    const names = Array.isArray(task.requested_departments) && task.requested_departments.length
      ? task.requested_departments.map(name => departmentNames[name] || name).join(", ")
      : "დეპარტამენტს დირექტორი შეარჩევს";
    const date = task.created_at ? new Date(task.created_at).toLocaleString("ka-GE") : "";
    meta.textContent = `${names}${date ? " • " + date : ""}`;
    info.append(title, meta);

    const status = document.createElement("span");
    status.className = "status";
    if (task.status === "completed") status.classList.add("completed");
    if (task.status === "failed") status.classList.add("failed");
    status.textContent = statusNames[task.status] || task.status || "უცნობია";
    top.append(info, status);
    card.append(top);

    if (["completed", "failed", "submitted", "queued"].includes(task.status)) {
      const actions = document.createElement("div");
      actions.className = "task-actions";
      if (task.status === "completed" || task.status === "failed") {
        const view = document.createElement("button");
        view.type = "button";
        view.className = "button button-secondary";
        view.textContent = task.status === "completed" ? "შედეგის ნახვა" : "შეცდომის დეტალი";
        view.addEventListener("click", () => showTaskResult(task.id));
        actions.append(view);
      }
      if (task.status === "submitted" || task.status === "queued") {
        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.className = "button button-secondary";
        cancel.textContent = "გაუქმება";
        cancel.addEventListener("click", async () => {
          cancel.disabled = true;
          try {
            await apiRequest(
              `/v1/organizations/${encodeURIComponent(state.organizationId)}/tasks/${encodeURIComponent(task.id)}`,
              { method: "DELETE" }
            );
            showGlobal("დავალება გაუქმდა.");
            await loadTasks(true);
          } catch (error) {
            showGlobal(error.message, true);
            cancel.disabled = false;
          }
        });
        actions.append(cancel);
      }
      card.append(actions);
    }
    return card;
  }

  async function loadTasks(silent = false) {
    if (!state.organizationId || state.loadingTasks) return false;
    state.loadingTasks = true;
    try {
      const payload = await apiRequest(
        `/v1/organizations/${encodeURIComponent(state.organizationId)}/tasks?limit=50`
      );
      const tasks = Array.isArray(payload.tasks) ? payload.tasks : [];
      const list = $("tasks-list");
      list.replaceChildren();
      if (!tasks.length) {
        const empty = document.createElement("p");
        empty.className = "empty-state";
        empty.textContent = "დავალებები ჯერ არ არის. შექმენი პირველი დავალება.";
        list.append(empty);
      } else {
        for (const task of tasks) list.append(createTaskCard(task));
      }
      if (!silent) showGlobal("დავალებების სია განახლებულია.");
      return true;
    } catch (error) {
      if (!silent) showGlobal(error.message, true);
      return false;
    } finally {
      state.loadingTasks = false;
      void loadUsage(true);
      void loadSubscription(true);
    }
  }


  async function loadPreferences() {
    if (!state.organizationId || state.loadingPreferences) return;
    const organizationId = state.organizationId;
    state.loadingPreferences = true;
    try {
      const payload = await apiRequest(
        `/v1/organizations/${encodeURIComponent(organizationId)}/preferences`
      );
      if (state.organizationId !== organizationId) return;
      const selected = new Set(Array.isArray(payload.interested_departments) ? payload.interested_departments : []);
      document.querySelectorAll('input[name="interest"]').forEach((input) => {
        input.checked = selected.has(input.value);
      });
      $("notifications-enabled").checked = payload.notifications_enabled !== false;
      showMessage($("preferences-message"), payload.configured
        ? "შენახული ინტერესები ჩაიტვირთა."
        : "ჯერ არ აგირჩევია ინტერესები. მონიშნე სასურველი დეპარტამენტები.");
    } catch (error) {
      showMessage($("preferences-message"), error.message, true);
    } finally {
      state.loadingPreferences = false;
      if (state.organizationId && state.organizationId !== organizationId) {
        void loadPreferences();
      }
    }
  }

  async function loadSubscription(silent = true) {
    if (!state.organizationId || state.loadingSubscription) return;
    const organizationId = state.organizationId;
    state.loadingSubscription = true;
    try {
      const payload = await apiRequest(
        `/v1/organizations/${encodeURIComponent(organizationId)}/subscription`
      );
      if (state.organizationId !== organizationId) return;
      const catalog = await apiRequest("/v1/billing/plans");
      if (state.organizationId !== organizationId) return;

      const container = $("subscription-summary");
      container.replaceChildren();
      const number = (value) => new Intl.NumberFormat("ka-GE").format(value || 0);
      const plan = document.createElement("p");
      plan.className = "subscription-plan";
      plan.textContent = `${payload.plan.display_name} · ${payload.plan.monthly_price_usd} USD / თვე`;
      container.append(plan);

      const tasks = document.createElement("p");
      tasks.className = "subscription-usage";
      tasks.textContent = `დავალებები: ${number(payload.usage.monthly_tasks_used)} / ${number(payload.usage.monthly_task_limit)} · დარჩენილია ${number(payload.usage.monthly_tasks_remaining)}`;
      container.append(tasks);

      const active = document.createElement("p");
      active.className = "subscription-usage";
      active.textContent = `ერთდროულად აქტიური: ${number(payload.usage.active_tasks)} / ${number(payload.usage.concurrent_task_limit)}`;
      container.append(active);

      if (payload.usage.monthly_ai_budget_usd !== null && payload.usage.monthly_ai_budget_usd !== undefined) {
        const budget = document.createElement("p");
        budget.className = "subscription-usage";
        if (payload.usage.monthly_ai_cost_complete && payload.usage.monthly_ai_cost_usd !== null) {
          const money = (value) => new Intl.NumberFormat("en-US", {
            style: "currency",
            currency: "USD",
            maximumFractionDigits: 4,
          }).format(Number(value));
          budget.textContent = `AI ხარჯი (შეფასება): ${money(payload.usage.monthly_ai_cost_usd)} / ${money(payload.usage.monthly_ai_budget_usd)} · დარჩენილია ${money(payload.usage.monthly_ai_budget_remaining_usd)}`;
        } else if (payload.usage.monthly_ai_unpriced_events > 0) {
          budget.textContent = "ზოგი AI მოდელის ფასი დაუდგენელია — ახალი დავალებები დროებით შეჩერებულია ფასის გადამოწმებამდე.";
        } else {
          budget.textContent = "AI ხარჯის სრული ისტორია ვერ ეტევა ჩვენების ლიმიტში; სრული თანხა დროებით უცნობია.";
        }
        container.append(budget);
        const note = document.createElement("p");
        note.className = "footnote";
        note.textContent = "ბიუჯეტი ამოწმებს უკვე აღრიცხულ ტოკენების ღირებულებას; მიმდინარე დავალებამ შეიძლება ზღვარს გადააჭარბოს.";
        container.append(note);
      }

      const actions = $("plan-actions");
      actions.replaceChildren();
      const subscriptionIsPaidAndActive =
        payload.plan.plan_code !== "free"
        && ["active", "trialing"].includes(payload.subscription.status);
      const purchasablePlans = (catalog.plans || []).filter(
        (item) => item.sales_enabled
          && item.plan_code !== payload.plan.plan_code
          && !subscriptionIsPaidAndActive
      );
      for (const item of purchasablePlans) {
        const upgrade = document.createElement("button");
        upgrade.type = "button";
        upgrade.className = "button button-secondary";
        upgrade.textContent = `${item.display_name} · ${item.monthly_price_usd}/თვე`;
        upgrade.addEventListener("click", async () => {
          upgrade.disabled = true;
          try {
            const idempotencyKey = globalThis.crypto?.randomUUID?.()
              || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
            const checkout = await apiRequest(
              `/v1/organizations/${encodeURIComponent(organizationId)}/billing/checkout`,
              {
                method: "POST",
                headers: { "Idempotency-Key": idempotencyKey },
                body: JSON.stringify({ plan_code: item.plan_code }),
              }
            );
            window.location.assign(checkout.checkout_url);
          } catch (error) {
            showGlobal(error.message, true);
            upgrade.disabled = false;
          }
        });
        actions.append(upgrade);
      }

      if (payload.has_billing_customer) {
        const portal = document.createElement("button");
        portal.type = "button";
        portal.className = "button button-secondary";
        portal.textContent = "გადახდებისა და გამოწერის მართვა";
        portal.addEventListener("click", async () => {
          portal.disabled = true;
          try {
            const session = await apiRequest(
              `/v1/organizations/${encodeURIComponent(organizationId)}/billing/portal`,
              { method: "POST" }
            );
            window.location.assign(session.portal_url);
          } catch (error) {
            showGlobal(error.message, true);
            portal.disabled = false;
          }
        });
        actions.append(portal);
      }

      if (!purchasablePlans.length && payload.plan.plan_code === "free") {
        const note = document.createElement("p");
        note.className = "footnote";
        note.textContent = "ფასიანი პაკეტების შეძენა ჩაირთვება Stripe-ის კონფიგურაციისა და შემოწმების შემდეგ.";
        actions.append(note);
      }
      if (payload.usage.truncated) {
        const warning = document.createElement("p");
        warning.className = "footnote";
        warning.textContent = "დავალებების ისტორია ლიმიტს აღწევს; გამოყენების სრული რაოდენობა შესაძლოა მეტი იყოს.";
        container.append(warning);
      }
    } catch (error) {
      if (!silent) showGlobal(error.message, true);
    } finally {
      state.loadingSubscription = false;
      if (state.organizationId && state.organizationId !== organizationId) {
        void loadSubscription(true);
      }
    }
  }

  async function loadUsage(silent = true) {
    if (!state.organizationId || state.loadingUsage) return;
    const organizationId = state.organizationId;
    state.loadingUsage = true;
    try {
      const payload = await apiRequest(
        `/v1/organizations/${encodeURIComponent(organizationId)}/tasks/usage?limit=1000`
      );
      if (state.organizationId !== organizationId) return;
      const container = $("usage-summary");
      container.replaceChildren();

      const number = (value) => new Intl.NumberFormat("ka-GE").format(value || 0);
      const total = document.createElement("p");
      total.className = "usage-total";
      total.textContent = `${number(payload.totals?.total_tokens)} ტოკენი სულ`;
      container.append(total);

      const breakdown = (heading, values) => {
        const section = document.createElement("div");
        section.className = "usage-breakdown";
        const title = document.createElement("h3");
        title.textContent = heading;
        section.append(title);
        const entries = Object.entries(values || {}).sort(
          (a, b) => (b[1]?.total_tokens || 0) - (a[1]?.total_tokens || 0)
        );
        if (!entries.length) {
          const empty = document.createElement("p");
          empty.className = "muted";
          empty.textContent = "მონაცემები ჯერ არ არის.";
          section.append(empty);
        } else {
          for (const [name, stats] of entries) {
            const line = document.createElement("p");
            line.className = "usage-line";
            line.textContent = `${name.replaceAll("_", " ")} — ${number(stats.total_tokens)} ტოკენი · ${number(stats.requests)} მოთხოვნა`;
            section.append(line);
          }
        }
        container.append(section);
      };

      breakdown("პროვაიდერები", payload.by_provider);
      breakdown("AI აგენტები", payload.by_agent);

      const cost = document.createElement("p");
      cost.className = "usage-cost";
      cost.textContent = payload.cost_complete && payload.cost_usd !== null
        ? `AI ტოკენების სავარაუდო ღირებულება: ${payload.cost_usd} USD`
        : "ფულადი ღირებულება სრულად ვერ ითვლება — ზოგი მოდელის ტარიფი დადასტურებული არ არის.";
      container.append(cost);

      const note = document.createElement("p");
      note.className = "footnote";
      note.textContent = payload.cost_note || "ფულადი ღირებულება ჯერ არ არის დათვლილი.";
      container.append(note);
      if (payload.truncated) {
        const warning = document.createElement("p");
        warning.className = "footnote";
        warning.textContent = "ნაჩვენებია ბოლო 1,000 ჩანაწერი; სრული ისტორია შეზღუდულია.";
        container.append(warning);
      }
    } catch (error) {
      if (!silent) showGlobal(error.message, true);
    } finally {
      state.loadingUsage = false;
      if (state.organizationId && state.organizationId !== organizationId) {
        void loadUsage(true);
      }
    }
  }

  async function showTaskResult(taskId) {
    if (!state.organizationId) return;
    try {
      const payload = await apiRequest(
        `/v1/organizations/${encodeURIComponent(state.organizationId)}/tasks/${encodeURIComponent(taskId)}/result`
      );
      $("result-title").textContent = payload.status === "failed" ? "დავალების შესრულება ვერ დასრულდა" : "შესრულების შედეგი";
      const output = payload.status === "failed"
        ? { status: payload.status, error_code: payload.error_code || "UNKNOWN_ERROR" }
        : payload.result;
      $("result-content").textContent = JSON.stringify(output, null, 2);
      $("result-dialog").classList.remove("hidden");
    } catch (error) {
      showGlobal(error.message, true);
    }
  }

  $("auth-switch").addEventListener("click", () => {
    setAuthMode(state.authMode === "login" ? "register" : "login");
  });

  $("auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("auth-submit");
    button.disabled = true;
    showMessage(authMessage, "");
    const email = $("auth-email").value.trim();
    const password = $("auth-password").value;
    try {
      if (state.authMode === "register") {
        const result = await apiRequest("/v1/auth/register", {
          method: "POST",
          body: JSON.stringify({ email, password }),
        });
        showMessage(authMessage, result.message || "შეამოწმე ელფოსტა ანგარიშის დასადასტურებლად.");
      } else if (state.authMode === "recover") {
        const result = await apiRequest("/v1/auth/recover", {
          method: "POST",
          body: JSON.stringify({ email }),
        });
        showMessage(authMessage, result.message || "თუ ანგარიშის აღდგენა შესაძლებელია, ინსტრუქცია ელფოსტაზე გამოიგზავნება.");
      } else {
        const result = await apiRequest("/v1/auth/login", {
          method: "POST",
          body: JSON.stringify({ email, password }),
        });
        await enterWorkspace(result.session);
      }
    } catch (error) {
      showMessage(authMessage, error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("forgot-password").addEventListener("click", () => setAuthMode("recover"));

  $("password-reset-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("password-reset-submit");
    const password = $("reset-password").value;
    const confirmation = $("reset-password-confirm").value;
    if (password !== confirmation) {
      showMessage($("password-reset-message"), "პაროლები ერთმანეთს არ ემთხვევა.", true);
      return;
    }
    button.disabled = true;
    showMessage($("password-reset-message"), "");
    try {
      const result = await apiRequest("/v1/auth/password", {
        method: "POST",
        body: JSON.stringify({ password }),
      });
      clearSession();
      window.history.replaceState({}, "", "/");
      setAuthMode("login");
      showMessage(authMessage, result.message || "პაროლი განახლდა. ახლა შეგიძლია შეხვიდე სისტემაში.");
    } catch (error) {
      showMessage($("password-reset-message"), error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  function showPasswordResetForm() {
    $("auth-title").textContent = "ახალი პაროლის დაყენება";
    $("auth-description").textContent = "შეიყვანე ახალი პაროლი ანგარიშის აღსადგენად.";
    $("auth-form").classList.add("hidden");
    $("auth-switch").parentElement.classList.add("hidden");
    $("forgot-password").classList.add("hidden");
    $("password-reset-form").classList.remove("hidden");
    $("reset-password").focus();
  }

  async function handleAuthCallback() {
    const queryParams = new URLSearchParams(window.location.search);
    const tokenHash = queryParams.get("token_hash");
    const queryType = queryParams.get("type");
    const fragmentParams = new URLSearchParams(window.location.hash.slice(1));
    const fragmentType = fragmentParams.get("type");
    const fragmentAccessToken = fragmentParams.get("access_token");
    const fragmentRefreshToken = fragmentParams.get("refresh_token");

    // Supabase may return either a PKCE token_hash in the query string or
    // an implicit-flow session in the URL fragment.
    if (
      fragmentAccessToken
      && fragmentRefreshToken
      && ["recovery", "signup"].includes(fragmentType)
    ) {
      // Strip credentials from the address bar and browser history immediately.
      window.history.replaceState({}, "", window.location.pathname);
      const session = {
        access_token: fragmentAccessToken,
        refresh_token: fragmentRefreshToken,
      };
      if (fragmentType === "signup") {
        await enterWorkspace(session);
        showGlobal("ელფოსტა დადასტურდა. ანგარიში მზად არის.");
        return;
      }
      setSession(session);
      showPasswordResetForm();
      return;
    }

    if (!tokenHash || !["recovery", "signup"].includes(queryType)) return;

    // Remove the one-time token from the address bar and browser history immediately.
    window.history.replaceState({}, "", window.location.pathname);
    try {
      const payload = await apiRequest("/v1/auth/verify", {
        method: "POST",
        body: JSON.stringify({ token_hash: tokenHash, type: queryType }),
      });
      if (queryType === "signup") {
        await enterWorkspace(payload.session);
        showGlobal("ელფოსტა დადასტურდა. ანგარიში მზად არის.");
        return;
      }
      setSession(payload.session);
      showPasswordResetForm();
    } catch (error) {
      showMessage(authMessage, "ბმული ვადაგასულია ან უკვე გამოყენებულია. მოითხოვე ახალი ბმული.", true);
    }
  }

  $("create-org-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter;
    button.disabled = true;
    try {
      const name = $("organization-name").value.trim();
      await apiRequest("/v1/organizations", {
        method: "POST",
        body: JSON.stringify({ name }),
      });
      $("organization-name").value = "";
      await loadOrganizations();
      showGlobal("ორგანიზაცია შეიქმნა.");
    } catch (error) {
      showGlobal(error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("organization-select").addEventListener("change", async (event) => {
    state.organizationId = event.target.value;
    await loadTasks();
    await loadPreferences();
  });

  $("save-preferences").addEventListener("click", async () => {
    if (!state.organizationId) return;
    const button = $("save-preferences");
    button.disabled = true;
    showMessage($("preferences-message"), "");
    const interestedDepartments = Array.from(
      document.querySelectorAll('input[name="interest"]:checked')
    ).map(input => input.value);
    try {
      await apiRequest(
        `/v1/organizations/${encodeURIComponent(state.organizationId)}/preferences`,
        {
          method: "PUT",
          body: JSON.stringify({
            interested_departments: interestedDepartments,
            notifications_enabled: $("notifications-enabled").checked,
          }),
        }
      );
      showMessage($("preferences-message"), interestedDepartments.length
        ? "ინტერესები შენახულია. მიიღებ მხოლოდ მონიშნული სფეროების ანგარიშებს."
        : "შენახულია: დეპარტამენტები არ არის არჩეული, ამიტომ ყოველდღიური ანგარიშები არ მოვა.");
    } catch (error) {
      showMessage($("preferences-message"), error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("task-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!state.organizationId) return;
    const button = $("task-submit");
    button.disabled = true;
    showMessage(taskMessage, "");
    const requestedDepartments = Array.from(
      document.querySelectorAll('input[name="department"]:checked')
    ).map(input => input.value);
    try {
      const payload = {
        title: $("task-title").value.trim(),
        description: $("task-description").value.trim(),
        requested_departments: requestedDepartments,
      };
      const fingerprint = JSON.stringify({ organization_id: state.organizationId, ...payload });
      if (state.taskSubmissionFingerprint !== fingerprint || !state.taskSubmissionKey) {
        state.taskSubmissionFingerprint = fingerprint;
        state.taskSubmissionKey = globalThis.crypto?.randomUUID?.()
          || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
      }
      await apiRequest(
        `/v1/organizations/${encodeURIComponent(state.organizationId)}/tasks`,
        {
          method: "POST",
          headers: { "Idempotency-Key": state.taskSubmissionKey },
          body: JSON.stringify(payload),
        }
      );
      state.taskSubmissionKey = null;
      state.taskSubmissionFingerprint = null;
      $("task-title").value = "";
      $("task-description").value = "";
      document.querySelectorAll('input[name="department"]').forEach(input => { input.checked = false; });
      showMessage(taskMessage, "დავალება მიღებულია და რიგში გადაეცემა Worker-ს.");
      await loadTasks(true);
    } catch (error) {
      showMessage(taskMessage, error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("refresh-tasks").addEventListener("click", async () => {
    const button = $("refresh-tasks");
    if (button.disabled) return;
    button.disabled = true;
    const originalLabel = button.textContent;
    button.textContent = "იტვირთება...";
    showGlobal("მონაცემები ახლდება...");
    try {
      const tasksLoaded = await loadTasks(true);
      if (!tasksLoaded) throw new Error("დავალებები ვერ განახლდა. სცადე ხელახლა.");
      await Promise.all([loadPreferences(), loadUsage(false), loadSubscription(false)]);
      showGlobal("დავალებები და სამუშაო სივრცის მონაცემები განახლებულია.");
    } catch (error) {
      showGlobal(error.message || "განახლება ვერ მოხერხდა. სცადე ხელახლა.", true);
    } finally {
      button.disabled = false;
      button.textContent = originalLabel;
    }
  });
  $("refresh-usage").addEventListener("click", () => loadUsage(false));
  $("close-result").addEventListener("click", () => $("result-dialog").classList.add("hidden"));
  $("result-dialog").addEventListener("click", (event) => {
    if (event.target === $("result-dialog")) $("result-dialog").classList.add("hidden");
  });

  $("logout-button").addEventListener("click", async () => {
    try {
      await apiRequest("/v1/auth/logout", { method: "POST" });
    } catch {
      // Clear the local in-memory session even if the provider is unavailable.
    }
    clearSession();
  });

  function stopPolling() {
    if (state.pollHandle) window.clearInterval(state.pollHandle);
    state.pollHandle = null;
  }

  setAuthMode("login");
  void (async () => {
    await handleAuthCallback();
    if (!state.accessToken && !state.refreshToken) await restoreSavedSession();
  })();
})();
