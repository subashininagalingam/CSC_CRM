document.addEventListener("DOMContentLoaded", function () {

    
    const buttons = document.querySelectorAll(".tab-button");
    const tabs = document.querySelectorAll(".tab-content");

    if (buttons.length > 0) {

        buttons.forEach(button => {

            button.addEventListener("click", () => {

                buttons.forEach(btn => btn.classList.remove("tab-active"));
                button.classList.add("tab-active");

                tabs.forEach(tab => tab.classList.remove("active"));

                const target = button.getAttribute("data-tab");
                const tab = document.getElementById("tab-" + target);

                if (tab) {
                    tab.classList.add("active");
                }

            });

        });

    }

});

function toggleNote(el) {
    el.classList.toggle("expanded");
}


/* FILTER MENU */
function toggleFilterMenu() {

    const menu = document.getElementById("filterMenu");

    if (menu) {
        menu.classList.toggle("show");
    }

}


/* THREE DOT ACTION MENU
   Menu is position:fixed, so it floats above the table
   (no clipping, no extra scrollbar). Position is set from the button. */
function closeAllActionMenus() {

    document.querySelectorAll(".action-menu.show").forEach(menu => {
        menu.classList.remove("show");
    });

}

function toggleActionMenu(button) {

    const wrapper = button.closest(".action-menu-wrapper");
    const menu = wrapper ? wrapper.querySelector(".action-menu") : null;

    if (!menu) return;

    const wasOpen = menu.classList.contains("show");

    closeAllActionMenus();

    if (wasOpen) return;

    menu.classList.add("show");

    const rect = button.getBoundingClientRect();
    const menuHeight = menu.offsetHeight;
    const menuWidth = menu.offsetWidth;

    // below the button; if there is no space, open above it
    let top = rect.bottom + 6;

    if (top + menuHeight > window.innerHeight - 8) {
        top = rect.top - menuHeight - 6;
    }

    if (top < 8) top = 8;

    // right edge aligned with the button
    let left = rect.right - menuWidth;

    if (left < 8) left = 8;

    menu.style.top = top + "px";
    menu.style.left = left + "px";

}


/* CLOSE MENUS WHEN CLICK OUTSIDE */
document.addEventListener("click", function (event) {

    if (!event.target.closest(".action-menu-wrapper")) {
        closeAllActionMenus();
    }

    if (!event.target.closest(".filter-button") &&
        !event.target.closest(".filter-menu")) {

        const filterMenu = document.getElementById("filterMenu");

        if (filterMenu) {
            filterMenu.classList.remove("show");
        }

    }

});


window.addEventListener("resize", closeAllActionMenus);
document.addEventListener("scroll", closeAllActionMenus, true);