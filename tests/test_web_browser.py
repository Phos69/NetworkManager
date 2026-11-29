"""Exercise the shared UI in a real browser against simulated equipment."""

import os
import re
from threading import Thread

import pytest
from test_web_inventory import EXTENDER, GATEWAY, SWITCH
from werkzeug.serving import make_server

from network_manager import __version__
from network_manager.models import DhcpLease, StaticReservation
from network_manager.web.inventory import now
from network_manager.web.server import create_app

pytest_plugins = ["test_web_inventory"]


def ingress_proxy(app, prefix):
    def proxy(environ, start_response):
        request_path = environ["PATH_INFO"]
        if not request_path.startswith(prefix + "/"):
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Outside the fixture ingress route"]
        environ["SCRIPT_NAME"] = prefix
        environ["PATH_INFO"] = request_path[len(prefix) :]
        if environ["PATH_INFO"] == "/api/collect" and environ["REQUEST_METHOD"] == "POST":
            start_response("204 No Content", [])
            return [b""]
        environ["REMOTE_ADDR"] = "172.30.32.2"
        environ["HTTP_X_REMOTE_USER_ID"] = "test-admin"
        environ["HTTP_X_INGRESS_PATH"] = prefix
        return app(environ, start_response)

    return proxy


def fill_apparatus(page, profile, upstream=None):
    form = page.locator("#profile-form")
    form.locator('[name="label"]').fill(profile["label"])
    form.get_by_label("Ruolo", exact=True).select_option(profile["role"])
    form.get_by_label("Driver", exact=True).select_option(profile["vendor"])
    if upstream:
        form.get_by_label("Apparato a monte", exact=True).select_option(label=upstream)
        form.get_by_label("Tipo di collegamento").select_option(profile["medium"])
        for field in ("parent_port", "child_port"):
            if field in profile:
                form.locator(f'[name="{field}"]').fill(profile[field])
    form.get_by_role("button", name="Continua").click()
    form.get_by_label("IPv4 di gestione").fill(profile["host"])
    if profile["vendor"] == "snmp":
        form.get_by_label("Utente SNMP").fill(profile["snmp_user"])
        form.get_by_label("Autenticazione SHA-256").fill(profile["auth_key"])
        form.get_by_label("Cifratura AES-128").fill(profile["priv_key"])
    else:
        assert form.locator("#snmp-details").is_hidden()
        form.get_by_label("Password router").fill(profile["password"])
    form.get_by_role("button", name="Prova in sola lettura").click()
    page.get_by_text("Connessione verificata in sola lettura", exact=False).wait_for()
    form.get_by_role("button", name="Salva e raccogli").click()
    page.get_by_text("Raccolta completata", exact=True).wait_for()
    assert page.locator("#profile-step").inner_text() == "Raccolta dati"
    expected_reads = {"snmp": 7, "technicolor_agmy2020": 4, "tplink_tl_wa850re": 3}[profile["vendor"]]
    if profile["vendor"] == "technicolor_agmy2020" and profile["role"] == "gateway":
        expected_reads += 1
    page.locator("#profile-progress").get_by_text(
        f"Letture completate · {expected_reads}/{expected_reads}", exact=True
    ).wait_for()
    page.get_by_role("button", name="Vai alla mappa").click()


def check_scroll_after_refresh(sort_button):
    result = sort_button.evaluate("""async button => {
        const table = button.closest(".scroll");
        const padding = document.body.style.paddingBottom;
        document.body.style.paddingBottom = window.innerHeight + 120 + "px";
        try {
            button.focus({preventScroll: true});
            table.scrollLeft = table.scrollWidth;
            window.scrollBy(0, button.getBoundingClientRect().bottom + 80);
            const before = [window.scrollY, table.scrollLeft];
            const group = table.closest("details");
            const container = group?.parentElement || table.parentElement;
            const selector = group ? `[data-category="${group.dataset.category}"] .scroll` : ".scroll";
            await update(true);
            await new Promise(requestAnimationFrame);
            return {before, after: [window.scrollY, container.querySelector(selector).scrollLeft],
                focused: document.activeElement.dataset.sort === button.dataset.sort};
        } finally {
            document.body.style.paddingBottom = padding;
        }
    }""")
    assert result["before"][0] > 0
    assert result["after"] == result["before"]
    assert result["focused"]


@pytest.mark.parametrize("ingress", [False, True], ids=["windows-direct", "ingress-mobile"])
def test_browser_inventory_and_operations(tmp_path, ingress, hardware, monkeypatch):
    browser_path = os.environ.get("NM_TEST_BROWSER")
    if not browser_path:
        pytest.skip("Impostare NM_TEST_BROWSER sul percorso di Chrome o Chromium.")
    pw = pytest.importorskip("playwright.sync_api")
    router, _, _ = hardware
    router.cfg.primary_dns = "192.168.1.53"
    networks = {
        "radio_2G": dict(radio="radio_2G", ssid="Casa", enabled=True, channel="6", password="fixture-key"),
        "radio_5G": dict(radio="radio_5G", ssid="Casa", enabled=False, channel="36", password="fixture-key-5"),
    }
    reboots = []
    monkeypatch.setattr(router, "get_internet_status", lambda: True, raising=False)
    monkeypatch.setattr(router, "get_wifi_networks", lambda: list(networks.values()), raising=False)
    monkeypatch.setattr(router, "get_wifi_network", networks.get, raising=False)
    monkeypatch.setattr(
        router, "set_wifi_network", lambda radio, changes: networks[radio].update(changes),
        raising=False,
    )
    monkeypatch.setattr(
        router, "schedule_reboot", lambda: reboots.append(True) or {"rebootTime": "soon"},
        raising=False,
    )
    app = create_app(tmp_path, ingress=ingress)
    prefix = "/hassio_ingress/test-network-manager" if ingress else ""
    server = make_server(
        "127.0.0.1", 0, ingress_proxy(app, prefix) if ingress else app, threaded=True
    )
    runner = Thread(target=server.serve_forever, daemon=True)
    runner.start()
    try:
        with pw.sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
            page = browser.new_page(viewport={"width": 430 if ingress else 1440, "height": 900})
            page.set_default_timeout(7000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            response = page.goto(f"http://127.0.0.1:{server.server_port}{prefix}/")
            assert response.ok
            version = page.locator(".brand .app-version")
            pw.expect(version).to_have_text(f"v{__version__}")
            pw.expect(version).to_be_visible()
            pw.expect(page.locator("nav").get_by_text("Porte", exact=True)).to_have_count(0)
            operations = page.locator(".brand + .operation-panel")
            pw.expect(operations).to_contain_text("Nessuna operazione in corso")
            operation_url = "**/api/operations"
            page.route(operation_url, lambda route: route.fulfill(json=[
                dict(phase="running", kind="write", target="Gateway casa", label="Prenotazioni DHCP",
                     step="Applicazione e verifica prenotazione", done=1, total=7),
                dict(phase="queued", kind="read", target="Switch studio", label="Raccolta dati"),
            ]))
            pw.expect(operations.locator('[data-phase="running"]')).to_contain_text("2/7")
            pw.expect(operations.locator('[data-phase="queued"]')).to_contain_text("In coda · posizione 1")
            page.unroute(operation_url)
            runtime = (
                "Home Assistant" if ingress else "Windows" if os.name == "nt" else "Host locale"
            )
            pw.expect(page.locator("#runtime")).to_contain_text(runtime)
            pw.expect(
                page.get_by_role("dialog", name="Configura il primo apparato")
            ).to_be_visible()
            pw.expect(page.locator('.graph-node[data-node="local"]')).to_contain_text("Host locale")
            page.evaluate("document.querySelector('meta[name=nm-token]').content = 'old-token'")
            fill_apparatus(page, dict(GATEWAY, vendor="technicolor_agmy2020"))
            page.locator("#add-device").click()
            fill_apparatus(page, dict(SWITCH, parent_port="1", child_port="2"), GATEWAY["label"])
            page.locator("#add-device").click()
            fill_apparatus(page, EXTENDER, SWITCH["label"])
            inventory = app.extensions["network_service"]
            profiles = inventory.rows("profiles")
            pw.expect(
                page.locator(".graph-node").filter(has_text=GATEWAY["label"]).locator(".node-presence")
            ).to_have_text("Online · lettura riuscita")
            pw.expect(page.locator(".graph-node").filter(has_text=SWITCH["label"])).to_contain_text(
                "Porta 1 ↔ Porta 2"
            )
            for fixture, outcome in [(GATEWAY, "online"), (EXTENDER, "offline")]:
                profile = profiles[fixture["host"]]
                inventory.save(
                    "apparatus-ping",
                    profile["id"],
                    dict(address=profile["host"], outcome=outcome, time=now()),
                )
            page.reload()
            pw.expect(
                page.locator(".graph-node")
                .filter(has_text=GATEWAY["label"])
                .locator(".node-presence")
            ).to_have_text("Online")
            pw.expect(
                page.locator(".graph-node")
                .filter(has_text=EXTENDER["label"])
                .locator(".node-presence")
            ).to_have_text("Non risponde al ping")
            pw.expect(page.locator(".legend")).to_contain_text("Cablato")
            pw.expect(page.locator(".legend")).to_contain_text("Wi-Fi")
            assert page.locator("#map canvas").evaluate(
                "canvas => canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data.some(v => v !== 0)"
            )
            gateway_card = page.locator(".graph-node").filter(has_text=GATEWAY["label"])
            pw.expect(gateway_card.locator(".graph-role")).to_have_text("Gateway · DHCP")
            pw.expect(gateway_card.locator(".graph-address")).to_have_text(GATEWAY["host"])
            pw.expect(gateway_card.locator('[title="Internet connesso"].active')).to_be_visible()
            pw.expect(gateway_card.locator('[title="Wi-Fi attivo · Casa"].active')).to_be_visible()
            gateway_card.click()
            inspector = page.locator("#inspector")
            pw.expect(inspector.get_by_role("link", name="Apri amministrazione")).to_have_attribute(
                "href", "http://192.168.1.1/"
            )
            for action in ["Leggi configurazione", "Riavvia", "Modifica profilo"]:
                icon = inspector.get_by_role("button", name=action).locator(".apparatus-icon")
                pw.expect(icon).to_be_visible()
                assert icon.evaluate("(node) => getComputedStyle(node).maskImage.includes('/mdi/')")

            pw.expect(inspector.locator("details")).to_have_count(3)
            pw.expect(inspector.locator('details[data-section="ip"]')).to_contain_text("192.168.1.53")
            inspector.get_by_text("DHCP", exact=True).click()
            pw.expect(inspector.locator('details[data-section="dhcp"]')).to_contain_text("192.168.1.99")
            toggle = inspector.get_by_role("checkbox", name="DHCP attivo")
            pw.expect(toggle).to_be_checked()
            toggle.click()
            dhcp_editor = page.get_by_role("dialog", name="Modifica DHCP")
            pw.expect(dhcp_editor.get_by_role("checkbox", name="DHCP attivo")).not_to_be_checked()
            page.locator("#device-settings-close").click()
            pw.expect(toggle).to_be_checked()
            inspector.get_by_text("Wi-Fi", exact=True).click()
            pw.expect(inspector.get_by_role("heading", name="2,4 GHz")).to_be_visible()
            pw.expect(inspector.get_by_role("heading", name="5 GHz")).to_be_visible()
            assert inspector.locator(".device-sections").evaluate(
                "box => box.scrollHeight > box.clientHeight && getComputedStyle(box).overflowY === 'auto'"
            )
            assert "fixture-key" not in page.evaluate("async () => (await fetch('api/state')).text()")
            page.evaluate("""() => {
                window.originalFetch = window.fetch;
                window.fetch = async (...args) => {
                    if (String(args[0]).endsWith("api/wifi-key")) {
                        setTimeout(() => {
                            profileById(selectedNode).ping = {
                                address: "192.168.1.1", outcome: "online", time: new Date().toISOString()
                            };
                            drawInspector();
                        }, 50);
                        await new Promise(resolve => setTimeout(resolve, 400));
                    }
                    return window.originalFetch(...args);
                };
            }""")
            inspector.get_by_role("button", name="Mostra password Wi-Fi 5 GHz").click()
            pw.expect(inspector.get_by_role("button", name="Lettura password Wi-Fi 5 GHz")).to_be_disabled()
            pw.expect(inspector.get_by_text("fixture-key-5", exact=True)).to_be_visible()
            page.evaluate("async () => { window.fetch = window.originalFetch; await update(true); }")
            pw.expect(inspector.get_by_text("fixture-key-5", exact=True)).to_be_visible()
            inspector.get_by_role("button", name="Nascondi password Wi-Fi 5 GHz").click()
            pw.expect(inspector.get_by_text("fixture-key-5", exact=True)).to_have_count(0)
            pw.expect(inspector.get_by_role("button", name="Modifica IP Settings")).to_be_enabled()
            pw.expect(inspector.get_by_role("button", name="Modifica DHCP")).to_be_enabled()
            inspector.get_by_role("button", name="Modifica Wi-Fi").click()
            wifi_editor = page.get_by_role("dialog", name="Modifica Wi-Fi")
            wifi_editor.get_by_label("Banda").select_option("radio_5G")
            wifi_editor.get_by_label("SSID").fill("Casa 5 GHz aggiornata")
            wifi_editor.get_by_role("button", name="Anteprima modifiche").click()
            review = page.locator("#review")
            pw.expect(review).to_contain_text("Casa 5 GHz aggiornata")
            assert networks["radio_5G"]["ssid"] == "Casa"
            review.get_by_role("button", name="Applica e verifica").click()
            pw.expect(inspector).to_contain_text("Casa 5 GHz aggiornata")
            assert networks["radio_2G"]["ssid"] == "Casa"
            inspector.get_by_role("button", name="Riavvia").click()
            dialog = page.get_by_role("dialog", name=f"Riavvia {GATEWAY['label']}")
            pw.expect(dialog).to_be_visible()
            assert not reboots
            dialog.get_by_role("button", name="Conferma riavvio").click()
            pw.expect(page.locator("#notice")).to_contain_text("Riavvio programmato")
            assert reboots == [True]
            page.locator(".graph-node").filter(has_text=EXTENDER["label"]).click()
            inspector.get_by_text("Wi-Fi", exact=True).click()
            pw.expect(inspector).to_contain_text("Terrazza · osservato sui client")
            pw.expect(inspector.get_by_role("button", name="Riavvia")).to_be_disabled()
            with page.expect_response(
                lambda response: response.url.endswith("/api/device-refresh")
            ) as retry:
                inspector.get_by_role("button", name="Leggi configurazione").click()
            assert retry.value.ok and retry.value.json()["message"] == "Raccolta avviata."
            pw.expect(operations).to_contain_text("Nessuna operazione in corso")
            pw.expect(inspector.locator('details[data-section="wifi"]')).to_have_js_property("open", True)
            pw.expect(page.locator("#notice")).to_be_hidden()
            pw.expect(page.locator("#clients-table tbody tr")).to_have_count(1)
            pw.expect(page.locator("#clients-table")).to_contain_text("Tablet")
            pw.expect(page.locator("#clients-table")).to_contain_text("Wi-Fi · Terrazza")
            pw.expect(page.locator(".graph-node").filter(has_text=EXTENDER["label"])).to_contain_text(
                "0 con categoria · 1 senza"
            )
            page.locator("#filter-apparatus").select_option("")
            pw.expect(page.locator("#clients-table tbody tr")).to_have_count(2)
            clients = page.locator("#clients-table")
            columns = ["Tag", "Categoria", "IPv4 / IPv6", "MAC", "Switch port / SSID", "HomeAssistant"]
            pw.expect(clients.locator("thead th")).to_have_count(7)
            for name in columns:
                sort = clients.get_by_role("button", name=f"Ordina per {name}", exact=True)
                sort.click()
                header = sort.locator("..")
                first_order = header.get_attribute("aria-sort")
                sort.click()
                assert header.get_attribute("aria-sort") != first_order
            clients.get_by_role("button", name="Ordina per IPv4 / IPv6", exact=True).click()
            clients.get_by_role("button", name="Ordina per IPv4 / IPv6", exact=True).click()
            pw.expect(clients.locator("tbody tr").first).to_contain_text("Tablet")
            check_scroll_after_refresh(clients.get_by_role("button", name="Ordina per Tag", exact=True))
            clients.get_by_role("button", name="Scegli icona per lampada", exact=True).click()
            picker = page.locator("#icon-picker")
            picker.get_by_label("Cerca icona MDI").fill("monitor")
            picker.get_by_role("button", name="mdi:monitor", exact=True).click()
            pw.expect(picker).not_to_be_visible()
            lamp = clients.locator("tr").filter(has=page.get_by_role("button", name="lampada", exact=True))
            pw.expect(lamp.locator("img")).to_have_attribute("src", "mdi/monitor.svg?v=1")
            page.reload()
            lamp = page.locator("#clients-table tbody tr").filter(has=page.get_by_role("button", name="lampada", exact=True))
            pw.expect(lamp.locator("img")).to_have_attribute("src", "mdi/monitor.svg?v=1")
            page.get_by_role("button", name="lampada", exact=True).click()
            # Hold this save response until the user closes the editor.
            page.evaluate("""() => {
                const original = window.fetch;
                const closed = new Promise(resolve =>
                    document.querySelector("#client-editor").addEventListener("close", resolve, {once: true}));
                window.fetch = async (...args) => {
                    const response = await original(...args);
                    if (response.url.endsWith("/api/clients")) {
                        window.fetch = original;
                        await closed;
                    }
                    return response;
                };
            }""")
            page.locator("#client-category").select_option("tv")
            page.get_by_role("button", name="Salva categoria", exact=True).click()
            pw.expect(page.locator("#client-category")).to_have_value("tv")
            pw.expect(lamp.locator("img")).to_have_attribute("src", "mdi/monitor.svg?v=1")
            page.locator("#client-close").click()
            lamp.get_by_role("button", name="Scegli icona per lampada", exact=True).click()
            picker.get_by_role("button", name="Usa icona della categoria", exact=True).click()
            pw.expect(lamp.locator("img")).to_have_attribute("src", "mdi/television.svg?v=1")
            page.get_by_role("button", name="Apparati", exact=False).click()
            tv = page.locator('#category-client-lists details[data-category="tv"]')
            pw.expect(tv).to_contain_text("lampada")
            pw.expect(tv.locator("tbody tr")).to_have_count(1)
            pw.expect(tv.locator("tbody img")).to_have_attribute("src", "mdi/television.svg?v=1")
            readings = page.locator("#profile-list details").first
            readings.locator("summary").click()
            if not tv.evaluate("group => group.open"):
                tv.locator("summary").click()
            check_scroll_after_refresh(tv.get_by_role("button", name="Ordina per Tag", exact=True))
            pw.expect(readings).to_have_js_property("open", True)
            page.get_by_role("button", name="Mappa di rete", exact=False).click()
            page.get_by_role("button", name="lampada", exact=True).click()
            pw.expect(page.locator(".graph-node.related")).to_have_count(1)
            pw.expect(page.locator(".graph-node.related")).to_contain_text(SWITCH["label"])
            pw.expect(page.get_by_role("dialog", name="lampada")).to_contain_text(
                "Raggiungibile attraverso la porta"
            )
            page.locator("#client-editor input[maxlength='80']").fill("Luce studio")
            page.get_by_role("button", name="Salva tag", exact=True).click()
            pw.expect(page.get_by_role("dialog", name="Luce studio")).to_be_visible()
            page.get_by_role("button", name="Riserva IP").click()
            pw.expect(page.get_by_role("heading", name="DHCP", exact=True)).to_be_visible()
            page.locator('#reserve-form [name="ip"]').fill("192.168.1.19")
            page.get_by_role("button", name="Anteprima prenotazione").click()
            page.get_by_role("button", name="Applica e verifica").click()
            pw.expect(page.locator("#dhcp-detail")).to_contain_text("192.168.1.19")
            pw.expect(page.locator("#dhcp-rules")).to_contain_text("Luce studio")
            page.get_by_role("button", name="Mappa di rete", exact=False).click()
            reserved = page.locator("#clients-table tbody tr.dhcp-reserved")
            pw.expect(reserved).to_have_count(1)
            pw.expect(reserved).to_contain_text("IP riservato DHCP")

            switch_mac = "aa:bb:cc:dd:ee:72"
            router.leases.extend([
                DhcpLease("Console", "192.168.1.42", "aa:bb:cc:dd:ee:42"),
                DhcpLease("Alias switch", SWITCH["host"], switch_mac, address_source="DHCP"),
                DhcpLease("Alias extender", EXTENDER["host"], "aa:bb:cc:dd:ee:73", address_source="Static"),
            ])
            page.locator('[data-view="dhcp"]').click()
            refresh_dhcp = page.locator("#dhcp-summary").get_by_role("button", name="Leggi configurazione")
            refresh_dhcp.click()
            rules = page.locator("#dhcp-rules")
            switch_row = rules.locator("tbody tr[data-apparatus]").filter(has_text=SWITCH["label"])
            extender_row = rules.locator("tbody tr[data-apparatus]").filter(has_text=EXTENDER["label"])
            pw.expect(switch_row).to_contain_text("DHCP senza prenotazione")
            pw.expect(extender_row).to_contain_text("IP statico")
            pw.expect(switch_row.get_by_role("button", name="Rimuovi")).to_have_count(0)
            assert switch_row.evaluate("(row) => getComputedStyle(row).backgroundColor") == (
                extender_row.evaluate("(row) => getComputedStyle(row).backgroundColor")
            )
            rules.get_by_role("button", name="Ordina per Assegnazione IP").click()
            pw.expect(switch_row).to_contain_text("DHCP senza prenotazione")
            candidates = page.locator("#dhcp-candidates")
            pw.expect(candidates.locator("tbody tr")).to_have_count(2)
            pw.expect(candidates.locator("tbody tr").first).to_contain_text("Console")
            candidates.get_by_role("button", name="Ordina per IPv4 osservato").click()
            pw.expect(candidates.locator("tbody tr").first).to_contain_text("Tablet")
            candidates.get_by_role("checkbox", name="Seleziona tutti i client senza prenotazione").check()
            edited_ip = candidates.get_by_label("IPv4 da riservare per Console")
            pw.expect(edited_ip).to_have_value("192.168.1.42")
            edited_ip.fill("192.168.1.43")
            candidates.get_by_role("button", name="Ordina per MAC").click()
            pw.expect(edited_ip).to_have_value("192.168.1.43")
            page.get_by_role("button", name="Anteprima prenotazioni", exact=True).click()
            preview = page.locator("#review")
            pw.expect(preview.locator("tbody tr")).to_have_count(2)
            pw.expect(preview).to_contain_text("Console")
            assert len(router.rules) == 1
            preview.get_by_role("button", name="Applica e verifica").click()
            pw.expect(rules.locator("tbody tr")).to_have_count(6)
            pw.expect(rules).to_contain_text("192.168.1.43")
            pw.expect(candidates).to_contain_text("Nessun client senza prenotazione")
            rules.get_by_role("button", name="Ordina per Tag").click()
            pw.expect(rules.locator("tbody tr").first).to_contain_text("Console")
            router.rules.append(StaticReservation("fixture", "192.168.1.22", switch_mac))
            refresh_dhcp.click()
            pw.expect(switch_row).to_have_count(1)
            pw.expect(switch_row).to_contain_text("DHCP riservato")
            pw.expect(switch_row).to_contain_text("192.168.1.22")
            pw.expect(switch_row).to_contain_text("IP di gestione · 192.168.1.2")
            pw.expect(switch_row.get_by_role("button", name="Rimuovi")).to_have_count(1)

            pw.expect(page.get_by_text(re.compile(r"\bVLAN\b", re.I))).to_have_count(0)
            page.get_by_role("button", name="Migrazione", exact=False).click()
            page.locator("#migration-host").select_option(GATEWAY["host"])
            with page.expect_download() as exported:
                page.get_by_role("button", name="Esporta DHCP").click()
            assert exported.value.suggested_filename == "dhcp-192.168.1.1.json"
            page.locator('#import-form [name="file"]').set_input_files(exported.value.path())
            page.get_by_role("button", name="Esamina profilo").click()
            pw.expect(page.locator("#notice")).to_contain_text("ha già la configurazione richiesta")
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            page.get_by_role("button", name="Apparati", exact=False).click()
            page.locator("#profile-list tr").filter(
                has=page.get_by_text(SWITCH["label"], exact=True)
            ).get_by_role("button", name="Modifica").click()
            page.locator("#profile-close").click()
            page.locator("#add-profile").click()
            assert page.locator('#profile-form [name="id"]').input_value() == ""
            fill_apparatus(
                page,
                dict(
                    GATEWAY,
                    host="192.168.1.4",
                    label="Technicolor secondario",
                    vendor="technicolor_agmy2020",
                    role="switch",
                    medium="wired",
                ),
                SWITCH["label"],
            )
            pw.expect(
                page.locator(".graph-node").filter(has_text="Technicolor secondario")
            ).to_have_count(1)
            mac = "aa:bb:cc:dd:ee:99"
            with inventory.connect(write=True) as db:
                inventory.ensure_client(db, mac, "ha")
            page.evaluate("update(true)")
            page.locator("#filter-apparatus").select_option("unassigned")
            row = page.locator("#clients-table tbody tr").filter(has_text=mac)
            pw.expect(row.locator(".client-icon-button")).to_have_attribute(
                "data-connectivity", "unseen"
            )
            row.get_by_role("button", name=f"Assegna apparato a {mac}").click()
            client_editor = page.get_by_role("dialog", name=mac)
            client_editor.get_by_label("Tag per questo MAC").fill("Telefono di prova")
            client_editor.get_by_role("button", name="Salva tag").click()
            client_editor = page.get_by_role("dialog", name="Telefono di prova")
            pw.expect(row.get_by_role("button", name="Telefono di prova", exact=True)).to_be_visible()
            parent = client_editor.get_by_label("Apparato padre")
            medium = client_editor.get_by_label("Tipo di collegamento")
            save_link = client_editor.get_by_role("button", name="Salva collegamento")
            apparatus_filter = page.locator("#filter-apparatus")
            pw.expect(medium).to_be_disabled()
            parent.select_option(label=SWITCH["label"])
            medium.select_option("wired")
            save_link.click()
            pw.expect(client_editor).to_contain_text("Cablato · Assegnato manualmente")
            pw.expect(row).to_have_count(0)
            page.locator("#client-close").click()
            apparatus_filter.select_option(label=SWITCH["label"])
            pw.expect(row.get_by_text("Cablato", exact=True)).to_be_visible()
            row.get_by_role("button", name="Telefono di prova", exact=True).click()
            pw.expect(medium).to_have_value("wired")
            medium.select_option("wifi")
            save_link.click()
            pw.expect(client_editor).to_contain_text("Wi-Fi · Assegnato manualmente")
            pw.expect(row.get_by_text("Wi-Fi", exact=True)).to_have_count(1)
            pw.expect(medium).to_have_value("wifi")
            parent.select_option("")
            pw.expect(medium).to_be_disabled()
            save_link.click()
            pw.expect(row).to_have_count(0)
            page.locator("#client-close").click()
            apparatus_filter.select_option("unassigned")
            pw.expect(row).to_have_count(1)
            row.get_by_role("button", name="Telefono di prova", exact=True).click()
            remove = client_editor.get_by_role("button", name="Elimina dall’inventario")
            remove.click()
            delete_dialog = page.get_by_role("dialog", name="Elimina client")
            pw.expect(delete_dialog).to_contain_text("Telefono di prova")
            page.locator("#topology-close").click()
            pw.expect(client_editor).to_be_visible()
            pw.expect(row).to_have_count(1)
            remove.click()
            delete_dialog.get_by_role("button", name="Conferma eliminazione").click()
            pw.expect(row).to_have_count(0)
            pw.expect(client_editor).to_be_hidden()
            if ingress:
                with inventory.connect(write=True) as db:
                    inventory.sync_ha_server(db, "supervisor", "192.168.1.9")
                page.evaluate("update(true)")
                local = page.locator(".graph-node").filter(has_text="Home Assistant")
                pw.expect(local).to_have_count(1)
                pw.expect(local).to_contain_text("Server · Host locale")
                pw.expect(page.locator('.graph-node[data-node="local"]')).to_have_count(0)
            else:
                page.locator("#add-device").click()
                form = page.locator("#profile-form")
                form.get_by_label("Ruolo", exact=True).select_option("server")
                form.get_by_label("Driver", exact=True).select_option("homeassistant")
                form.locator('[name="label"]').fill("Home Assistant remoto")
                form.get_by_role("button", name="Continua").click()
                pw.expect(form.get_by_label("Password router")).to_be_hidden()
                form.get_by_label("IPv4 di gestione").fill("192.168.1.9")
                form.get_by_role("button", name="Salva apparato").click()
                pw.expect(page.locator(".graph-node").filter(has_text="Home Assistant remoto")).to_have_count(1)
                pw.expect(page.locator('.graph-node[data-node="local"]')).to_have_count(1)
            ha_card = page.locator(".graph-node").filter(has_text="Home Assistant")
            ha_card.click()
            ha_admin_url = f"http://127.0.0.1:{server.server_port}/" if ingress else "http://192.168.1.9:8123/"
            pw.expect(inspector.get_by_role("link", name="Apri amministrazione")).to_have_attribute(
                "href", ha_admin_url
            )
            page.get_by_role("button", name="Impostazioni", exact=True).click()
            settings = page.locator("#settings")
            form = settings.locator("#schedule-form")
            pw.expect(form.get_by_label("Secondi tra due ping")).to_have_value("10")
            form.get_by_label("Secondi tra due ping").fill("45")
            form.get_by_label("Inizio fascia ping").fill("22:00")
            form.get_by_label("Fine fascia ping").fill("06:00")
            form.get_by_label("Orario giornaliero facoltativo").fill("06:30")
            pw.expect(form.get_by_label("Ore tra le letture complete")).to_be_disabled()
            page.evaluate("update(true)")
            pw.expect(form.get_by_label("Secondi tra due ping")).to_have_value("45")
            form.get_by_role("button", name="Salva pianificazione").click()
            pw.expect(page.locator("#notice")).to_contain_text("Pianificazione salvata")
            pw.expect(settings.locator("#apparatus-capabilities")).to_contain_text("Riavvio supportato")
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            page.reload()
            page.get_by_role("button", name="Impostazioni", exact=True).click()
            pw.expect(form.get_by_label("Secondi tra due ping")).to_have_value("45")
            pw.expect(form.get_by_label("Orario giornaliero facoltativo")).to_have_value("06:30")
            assert not errors, errors
            page.close()
            browser.close()
    finally:
        server.shutdown()
        runner.join(timeout=5)
        server.server_close()
