(function () {
  "use strict";

  var body = document.body;
  var toggle = document.querySelector(".menu-toggle");
  var menu = document.getElementById("site-menu");

  function closeMenu() {
    if (!toggle || !menu) {
      return;
    }
    toggle.setAttribute("aria-expanded", "false");
    menu.setAttribute("data-open", "false");
  }

  if (toggle && menu) {
    toggle.addEventListener("click", function () {
      var isOpen = toggle.getAttribute("aria-expanded") === "true";
      toggle.setAttribute("aria-expanded", String(!isOpen));
      menu.setAttribute("data-open", String(!isOpen));
    });

    menu.querySelectorAll("a").forEach(function (link) {
      link.addEventListener("click", closeMenu);
    });

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        closeMenu();
        toggle.focus();
      }
    });
  }

  document.querySelectorAll(".tutorial-thumbnail img").forEach(function (image) {
    image.addEventListener("error", function () {
      image.hidden = true;
      image.closest(".tutorial-thumbnail").classList.add("is-fallback");
    });
  });

  if ("IntersectionObserver" in window) {
    body.setAttribute("data-reveal-ready", "true");
    var observer = new IntersectionObserver(function (entries, currentObserver) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          currentObserver.unobserve(entry.target);
        }
      });
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.12 });

    document.querySelectorAll(".reveal").forEach(function (element) {
      observer.observe(element);
    });
  } else {
    document.querySelectorAll(".reveal").forEach(function (element) {
      element.classList.add("is-visible");
    });
  }
}());
