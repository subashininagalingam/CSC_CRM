// ============================================================
// STUDENT REGISTER - LEAD AUTOFILL
// Type in First Name -> matching leads appear -> click one ->
// first name, last name, email, phone and course are filled in.
//  - suggestion box closes immediately after a lead is picked
//  - the course filled from the lead is LOCKED (cannot be changed)
//  - "Clear Form" unlocks the course again
//  - ENROLLED leads are never shown
// Load this file AFTER register.js
// ============================================================

console.log("lead_autofill.js v6 loaded");

if (window.__leadAutofillLoaded) {
    console.warn("lead_autofill.js was included twice - ignoring the second copy");
} else {
window.__leadAutofillLoaded = true;

document.addEventListener("DOMContentLoaded", () => {

    const form = document.getElementById("studentForm");
    const firstNameInput = document.getElementById("id_first_name");

    if (!form || !firstNameInput) return;

    const searchUrl = form.dataset.leadSearchUrl;
    if (!searchUrl) return;

    const lastNameInput = document.getElementById("id_last_name");
    const emailInput = document.getElementById("id_email");
    const phoneInput = document.getElementById("id_phone_no");
    const courseInput = document.getElementById("id_course");

    firstNameInput.setAttribute("autocomplete", "off");

    // true while a lead is being filled in -> typing events are ignored
    let filling = false;
    let timer = null;
    let requestId = 0;

    // ---------- suggestion box ----------
    const wrapper = firstNameInput.closest(".input-wrapper") || firstNameInput.parentElement;
    wrapper.classList.add("lead-autofill-wrapper");

    const box = document.createElement("div");
    box.className = "lead-suggestions";
    wrapper.appendChild(box);

    function hideBox() {
        box.innerHTML = "";
        box.style.display = "none";
    }

    function setValue(input, value) {
        if (!input) return;
        input.value = value || "";
        // let register.js run its own validation / sanitising
        input.dispatchEvent(new Event("input", { bubbles: true }));
    }

    // ---------- hidden lead_id (links the admission to the chosen lead) ----------
    let leadHidden = null;

    function setLeadId(id) {
        if (!leadHidden) {
            leadHidden = document.createElement("input");
            leadHidden.type = "hidden";
            leadHidden.name = "lead_id";
            form.appendChild(leadHidden);
        }
        leadHidden.value = id;
    }

    function clearLeadId() {
        if (leadHidden) {
            leadHidden.remove();
            leadHidden = null;
        }
    }

    // ---------- enrolled check ----------
    function isEnrolled(lead) {
        return String(lead.initial_status || "").toLowerCase() === "enrolled";
    }

    // ---------- course lock (course coming from the lead) ----------
    let courseHidden = null;
    let courseNote = null;

    function lockCourse() {

        if (!courseInput) return;

        // disabled selects are NOT submitted, so keep a hidden copy
        if (!courseHidden) {
            courseHidden = document.createElement("input");
            courseHidden.type = "hidden";
            courseHidden.name = courseInput.name;
            courseInput.insertAdjacentElement("afterend", courseHidden);
        }

        courseHidden.value = courseInput.value;

        courseInput.disabled = true;
        courseInput.dataset.autofillLocked = "1";
        courseInput.classList.add("locked-field");
        courseInput.style.backgroundColor = "#f3f4f6";
        courseInput.style.cursor = "not-allowed";

        if (!courseNote) {
            courseNote = document.createElement("small");
            courseNote.className = "course-lock-note";
            courseNote.style.cssText = "display:block;margin-top:4px;font-size:11px;color:#6b7280;";
            courseNote.innerHTML = '<i class="fas fa-lock"></i> Course is locked to the selected lead';
            const holder = courseInput.closest(".input-wrapper") || courseInput.parentElement;
            holder.insertAdjacentElement("afterend", courseNote);
        }
    }

    function unlockCourse() {

        if (!courseInput || !courseInput.dataset.autofillLocked) return;

        if (courseHidden) {
            courseHidden.remove();
            courseHidden = null;
        }

        courseInput.disabled = false;
        delete courseInput.dataset.autofillLocked;
        courseInput.classList.remove("locked-field");
        courseInput.style.backgroundColor = "";
        courseInput.style.cursor = "";

        if (courseNote) {
            courseNote.remove();
            courseNote = null;
        }
    }

    // ---------- course matching ----------
    // lead.course_interested is a choice value, the Course select holds
    // Course ids, so match on the visible course name.
    function selectCourse(lead) {

        if (!courseInput) return;

        // course already locked by the "add student from batch" flow -> keep it
        if (courseInput.dataset.locked) return;

        // a previous autofill may have locked it -> free it for the new lead
        unlockCourse();

        const wanted = [lead.course_interested_label]
            .filter(Boolean)
            .map(v => String(v).trim().toLowerCase());

        if (wanted.length === 0 && !lead.course_interested) return;

        const options = Array.from(courseInput.options).filter(o => o.value);

        // 1) exact match on Course id (the select option value IS the course id)
        // 2) exact match on course name
        // 3) loose match on course name
        const match =
            options.find(o => String(o.value) === String(lead.course_interested)) ||
            options.find(o => wanted.includes(o.textContent.trim().toLowerCase())) ||
            options.find(o => {
                const text = o.textContent.trim().toLowerCase();
                return wanted.some(w => text.includes(w) || w.includes(text));
            });

        if (match) {
            courseInput.value = match.value;
            // register.js listens to "change" -> fills duration/fee + loads batches
            courseInput.dispatchEvent(new Event("change", { bubbles: true }));

            // the course of the lead cannot be changed afterwards
            lockCourse();
        }
    }

    // ---------- close EVERY suggestion box on the page ----------
    function hideAllBoxes() {
        hideBox();
        document.querySelectorAll(".lead-suggestions").forEach(b => {
            b.innerHTML = "";
            b.style.display = "none";
        });
    }

    // ---------- select a lead ----------
    // Every step is isolated: if one step throws, the box is still closed and
    // the remaining steps (course lock, last-name error clean-up) still run.
    function selectLead(lead) {

        // stop any pending / in-flight search so the box can't reopen
        clearTimeout(timer);
        requestId++;

        // close the box FIRST - nothing below can keep it open any more
        hideAllBoxes();

        filling = true;

        const step = (name, fn) => {
            try { fn(); } catch (err) { console.error("lead_autofill step failed:", name, err); }
        };

        step("lead id", () => setLeadId(lead.id));

        step("names", () => {
            const parts = (lead.lead_name || "").trim().split(/\s+/);
            const first = parts.shift() || "";
            const last = parts.join(" ");

            // same as the Call Log page: set the value directly, do NOT fire an
            // "input" event on this field (that would start a new search)
            firstNameInput.value = first;
            setValue(lastNameInput, last);
        });

        step("email", () => setValue(emailInput, lead.email));

        step("phone", () => {
            if (phoneInput) {
                const digits = (lead.phone_no || "").replace(/\D/g, "").slice(-10);
                setValue(phoneInput, digits);
            }
        });

        step("course", () => selectCourse(lead));

        // single-word lead name -> Last Name stays empty; no red "required" error
        // right after autofill (it is checked on submit)
        step("last name error", () => {
            if (lastNameInput && !lastNameInput.value.trim()) {
                lastNameInput.classList.remove("error-input");
                const lastErr = lastNameInput.parentElement.querySelector(".custom-error");
                if (lastErr) lastErr.textContent = "";
            }
        });

        filling = false;

        // let register.js re-validate First Name - "blur" does not start a search
        step("first name validate", () => firstNameInput.dispatchEvent(new Event("blur")));

        hideAllBoxes();
    }

    // ---------- render ----------
    function renderSuggestions(leads) {

        // enrolled leads must never appear in the suggestions
        leads = (leads || []).filter(lead => !isEnrolled(lead));

        box.innerHTML = "";

        if (leads.length === 0) {
            const empty = document.createElement("div");
            empty.className = "lead-suggestion-empty";
            empty.textContent = "No leads found";
            box.appendChild(empty);
            box.style.display = "block";
            return;
        }

        leads.forEach(lead => {

            const item = document.createElement("div");
            item.className = "lead-suggestion-item";

            const name = document.createElement("span");
            name.className = "lead-suggestion-name";
            name.textContent = lead.lead_name;

            const meta = document.createElement("span");
            meta.className = "lead-suggestion-meta";
            meta.textContent = `${lead.phone_no || ""} • ${lead.course_interested_label || ""}`;

            item.appendChild(name);
            item.appendChild(meta);

            // mousedown fires before the input's blur, so the click is never lost
            item.addEventListener("mousedown", e => {
                e.preventDefault();
                selectLead(lead);
            });

            box.appendChild(item);
        });

        box.style.display = "block";
    }

    // ---------- search (debounced) ----------
    firstNameInput.addEventListener("input", (e) => {

        // value was set by selectLead() (script, not the user) -> do NOT search again
        if (filling || !e.isTrusted) return;

        // user is typing another name -> the previously chosen lead no longer applies
        clearLeadId();

        clearTimeout(timer);

        const query = firstNameInput.value.trim();

        if (query.length < 2) {
            hideBox();
            return;
        }

        timer = setTimeout(async () => {

            const thisRequest = ++requestId;

            try {
                const res = await fetch(`${searchUrl}?q=${encodeURIComponent(query)}`);
                if (!res.ok) throw new Error("search failed");
                const data = await res.json();

                // ignore out-of-order / cancelled responses
                if (thisRequest !== requestId) return;

                renderSuggestions(data.leads);

            } catch (err) {
                console.error(err);
                hideBox();
            }

        }, 300);
    });

    firstNameInput.addEventListener("keydown", e => {
        if (e.key === "Escape") hideBox();
    });

    // leaving the field closes the list (clicking a suggestion uses mousedown
    // + preventDefault, so it is not affected)
    firstNameInput.addEventListener("blur", () => {
        clearTimeout(timer);
        requestId++;
        hideBox();
    });

    document.addEventListener("click", e => {
        if (!wrapper.contains(e.target)) hideBox();
    });

    // "Clear Form" button -> close box + unlock the course
    form.addEventListener("reset", () => {
        clearTimeout(timer);
        requestId++;
        hideBox();
        unlockCourse();
        clearLeadId();
    });
});

}