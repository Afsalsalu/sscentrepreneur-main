(function () {
    "use strict";

    var body = document.body;

    function initIcons() {
        if (window.lucide && typeof window.lucide.createIcons === "function") {
            window.lucide.createIcons({ attrs: { "stroke-width": 1.8 } });
        }
    }

    function readJson(id) {
        var node = document.getElementById(id);
        if (!node) return { categories: [], series: [] };
        try {
            return JSON.parse(node.textContent || "{}");
        } catch (error) {
            return { categories: [], series: [] };
        }
    }

    function showChartEmpty(root, message) {
        root.innerHTML = '<div class="super-chart__empty"><svg data-lucide="bar-chart-3"></svg><span>' + message + '</span></div>';
        initIcons();
    }

    function renderLineChart(selector, data, color) {
        var root = document.querySelector(selector);
        if (!root) return;
        var values = data && data.series && data.series[0] ? data.series[0].data || [] : [];
        if (!values.length || values.every(function (value) { return Number(value) === 0; })) {
            showChartEmpty(root, root.getAttribute("data-chart-empty") || "No data available.");
            return;
        }
        if (!window.ApexCharts) return;
        new window.ApexCharts(root, {
            chart: { type: "area", height: 220, toolbar: { show: false }, zoom: { enabled: false }, fontFamily: "inherit", foreColor: "#91a0b4" },
            series: data.series,
            colors: [color],
            stroke: { curve: "smooth", width: 2.5 },
            fill: { type: "gradient", gradient: { shadeIntensity: 1, opacityFrom: .26, opacityTo: .04, stops: [0, 100] } },
            dataLabels: { enabled: false },
            grid: { borderColor: "#edf1f6", strokeDashArray: 4, padding: { left: 2, right: 4 } },
            xaxis: { categories: data.categories, axisBorder: { show: false }, axisTicks: { show: false }, labels: { style: { fontSize: "10px" }, rotate: 0, hideOverlappingLabels: true } },
            yaxis: { min: 0, forceNiceScale: true, labels: { style: { fontSize: "10px" }, formatter: function (value) { return Math.round(value); } } },
            tooltip: { theme: "light", x: { show: true }, y: { formatter: function (value) { return Math.round(value) + " registrations"; } } },
        }).render();
    }

    function renderDonutChart(selector, data) {
        var root = document.querySelector(selector);
        if (!root) return;
        var values = data && data.series && data.series[0] ? data.series[0].data || [] : [];
        if (!values.length || values.every(function (value) { return Number(value) === 0; })) {
            showChartEmpty(root, root.getAttribute("data-chart-empty") || "No data available.");
            return;
        }
        if (!window.ApexCharts) return;
        new window.ApexCharts(root, {
            chart: { type: "donut", height: 220, toolbar: { show: false }, fontFamily: "inherit" },
            series: values,
            labels: ["Active", "Pending", "Inactive"],
            colors: ["#37ba87", "#e7ab45", "#92a0b5"],
            stroke: { width: 3, colors: ["#fff"] },
            dataLabels: { enabled: false },
            legend: { show: false },
            plotOptions: { pie: { donut: { size: "73%", labels: { show: true, name: { show: true, color: "#7a899e", fontSize: "10px" }, value: { show: true, color: "#17233d", fontSize: "18px", fontWeight: 800, offsetY: 4, formatter: function (value) { return Math.round(value); } }, total: { show: true, label: "Centres", color: "#8c9aaf", fontSize: "10px", formatter: function (chartContext) { return chartContext.globals.seriesTotals.reduce(function (sum, value) { return sum + value; }, 0); } } } } } },
            tooltip: { theme: "light" },
        }).render();
    }

    function renderBarChart(selector, data) {
        var root = document.querySelector(selector);
        if (!root) return;
        var values = data && data.series && data.series[0] ? data.series[0].data || [] : [];
        if (!values.length) {
            showChartEmpty(root, root.getAttribute("data-chart-empty") || "No data available.");
            return;
        }
        if (!window.ApexCharts) return;
        new window.ApexCharts(root, {
            chart: { type: "bar", height: 225, toolbar: { show: false }, fontFamily: "inherit", foreColor: "#91a0b4" },
            series: data.series,
            colors: ["#668cf0"],
            plotOptions: { bar: { borderRadius: 5, barHeight: "48%", horizontal: true, distributed: false } },
            dataLabels: { enabled: false },
            grid: { borderColor: "#edf1f6", strokeDashArray: 4, padding: { left: 6, right: 8 } },
            xaxis: { categories: data.categories, min: 0, labels: { style: { fontSize: "10px" }, formatter: function (value) { return Math.round(value); } } },
            yaxis: { labels: { style: { fontSize: "10px" }, maxWidth: 120 } },
            tooltip: { theme: "light", y: { formatter: function (value) { return Math.round(value) + " centres"; } } },
        }).render();
    }

    function initSidebar() {
        var collapse = document.querySelector("[data-sidebar-collapse]");
        var mobile = document.querySelector("[data-sidebar-mobile]");
        var overlay = document.querySelector("[data-sidebar-overlay]");
        if (collapse) collapse.addEventListener("click", function () { body.classList.toggle("super-sidebar-collapsed"); });
        if (mobile) mobile.addEventListener("click", function () { body.classList.add("super-sidebar-open"); });
        if (overlay) overlay.addEventListener("click", function () { body.classList.remove("super-sidebar-open"); });
        document.querySelectorAll(".super-sidebar a").forEach(function (link) {
            link.addEventListener("click", function () { body.classList.remove("super-sidebar-open"); });
        });
    }

    function initUserMenu() {
        var trigger = document.querySelector("[data-user-menu]");
        var dropdown = document.querySelector("[data-user-dropdown]");
        if (!trigger || !dropdown) return;
        trigger.addEventListener("click", function (event) {
            event.stopPropagation();
            var isOpen = !dropdown.hasAttribute("hidden");
            if (isOpen) dropdown.setAttribute("hidden", ""); else dropdown.removeAttribute("hidden");
            trigger.setAttribute("aria-expanded", String(!isOpen));
        });
        document.addEventListener("click", function () { dropdown.setAttribute("hidden", ""); trigger.setAttribute("aria-expanded", "false"); });
    }

    function initSearch() {
        var input = document.querySelector("[data-dashboard-search]");
        var wrapper = document.querySelector(".super-header__search");
        if (!input) return;
        document.addEventListener("keydown", function (event) {
            if (event.key === "/" && document.activeElement !== input && !/input|textarea|select/i.test(document.activeElement.tagName)) {
                event.preventDefault(); input.focus(); if (wrapper) wrapper.classList.add("is-open");
            }
        });
        input.addEventListener("focus", function () { if (wrapper) wrapper.classList.add("is-open"); });
        input.addEventListener("input", function () {
            var query = input.value.trim().toLowerCase();
            document.querySelectorAll("[data-searchable]").forEach(function (item) {
                item.hidden = Boolean(query) && item.textContent.toLowerCase().indexOf(query) === -1;
            });
        });
    }

    function initRangeForm() {
        var select = document.querySelector("[data-range-select]");
        if (!select) return;
        var customInputs = document.querySelectorAll("[data-custom-date]");
        function updateState() {
            var enabled = select.value === "custom";
            customInputs.forEach(function (input) { input.disabled = !enabled; input.setAttribute("aria-disabled", String(!enabled)); });
        }
        select.addEventListener("change", updateState);
        updateState();
    }

    function initBulkExemptionReview() {
        var form = document.querySelector("[data-bulk-exemption-form]");
        if (!form) return;
        form.querySelectorAll("[data-bulk-review-card]").forEach(function (card) {
            var selector = card.querySelector("[data-bulk-select]");
            if (!selector) return;
            var fields = card.querySelectorAll("[data-bulk-field]");
            function updateState() {
                var selected = selector.checked;
                fields.forEach(function (field) {
                    field.disabled = !selected;
                    if (selected) field.setAttribute("required", "required");
                    else field.removeAttribute("required");
                });
                card.classList.toggle("is-selected", selected);
            }
            selector.addEventListener("change", updateState);
            updateState();
        });
    }

    initIcons();
    initSidebar();
    initUserMenu();
    initSearch();
    initRangeForm();
    initBulkExemptionReview();
    renderLineChart("#registrationTrendChart", readJson("registration-chart-data"), "#4f82ee");
    renderLineChart("#paymentTrendChart", readJson("payment-chart-data"), "#25ad86");
    renderDonutChart("#centreStatusChart", readJson("centre-status-chart-data"));
    renderBarChart("#stateDistributionChart", readJson("state-chart-data"));

    var clock = document.querySelector("[data-dashboard-clock]");
    function updateClock() {
        if (!clock) return;
        var formatted = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: true }).format(new Date());
        clock.textContent = formatted + " IST";
    }
    updateClock();
    window.setInterval(updateClock, 30000);

    var attentionTrigger = document.querySelector("[data-attention-trigger]");
    if (attentionTrigger) attentionTrigger.addEventListener("click", function () { var panel = document.getElementById("attention-panel"); if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" }); });
}());
