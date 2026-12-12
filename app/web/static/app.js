// Small progressive enhancements. Every form still works without JavaScript.

document.querySelectorAll("form[data-steps]").forEach((form) => {
  const steps = [...form.querySelectorAll("section.panel")];
  const count = document.querySelector("[data-step-count]");
  const track = form.querySelector(".step-track");
  const back = form.querySelector("[data-back]");
  const next = form.querySelector("button[type=submit]");
  const saveLabel = next.textContent;
  let current = 0;
  const markers = steps.map(() => track.appendChild(document.createElement("span")));
  track.hidden = false;

  function show(index, focus = true) {
    current = index;
    steps.forEach((step, i) => {
      step.hidden = i !== current;
      markers[i].classList.toggle("filled", i <= current);
    });
    count.textContent = `Step ${current + 1} of ${steps.length}`;
    back.hidden = current === 0;
    next.textContent = current === steps.length - 1 ? saveLabel : "Next →";
    if (focus) {
      const heading = steps[current].querySelector("h2");
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
      count.closest(".settings-head").scrollIntoView({ block: "nearest" });
    }
  }

  back.addEventListener("click", () => show(current - 1));
  form.addEventListener("submit", (event) => {
    if (current === steps.length - 1) return;
    event.preventDefault();
    show(current + 1);
  });
  show(0, false);
});

document.querySelectorAll(".slider input[type=range]").forEach((slider) => {
  const output = slider.closest(".slider").querySelector("output");
  const update = () => {
    output.value = slider.value + slider.dataset.unit;
    slider.setAttribute("aria-valuetext", output.value);
  };
  slider.addEventListener("input", update);
  update();
});

// Reading progress bar (the marigold line at the top).
(() => {
  const bar = document.querySelector(".progress span");
  if (!bar) return;
  const update = () => {
    const max = document.documentElement.scrollHeight - innerHeight;
    bar.style.width = max > 0 ? `${Math.min(100, (scrollY / max) * 100)}%` : "0";
  };
  addEventListener("scroll", update, { passive: true });
  addEventListener("resize", update);
  update();
})();

// "Refresh brief": a live run takes a while, so say what's happening.
document.querySelectorAll("form[data-run]").forEach((form) => {
  form.addEventListener("submit", () => {
    const button = form.querySelector("button");
    const status = form.querySelector(".run-status");
    button.disabled = true;
    button.textContent = "Building your brief…";
    if (status) status.textContent = "Collecting, summarizing and fact-checking. This can take a minute.";
  });
});

// More / Less: save without reloading. Clicking the active button again clears the vote.
document.querySelectorAll("form[data-vote]").forEach((form) => {
  form.addEventListener("click", async (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    event.preventDefault();
    const wasPressed = button.getAttribute("aria-pressed") === "true";
    const body = new FormData(form);
    body.set("value", wasPressed ? "0" : button.value);
    try {
      const res = await fetch(form.action, { method: "POST", body, headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error(res.statusText);
      const { value } = await res.json();
      form.querySelectorAll("button").forEach((b) =>
        b.setAttribute("aria-pressed", String(Number(b.value) === value && value !== 0)));
    } catch {
      form.requestSubmit(button); // fall back to a normal form post
    }
  });
});
