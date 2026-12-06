// Picture picker: <input type="file" multiple data-picture-picker> plus <div data-picture-thumbs>.
// Shows a thumbnail for each chosen picture with a remove button, keeps the input's files in sync, caps at 10.
(() => {
  const MAX = 10;
  document.querySelectorAll("[data-picture-picker]").forEach((input) => {
    const box = input.parentElement.querySelector("[data-picture-thumbs]");
    let files = [];
    function sync() {
      const transfer = new DataTransfer();
      files.forEach((f) => transfer.items.add(f));
      input.files = transfer.files;
      box.textContent = "";
      files.forEach((f, i) => {
        const wrap = document.createElement("div");
        wrap.className = "thumb";
        const img = document.createElement("img");
        img.alt = f.name;
        img.src = URL.createObjectURL(f);
        const remove = document.createElement("button");
        remove.type = "button";
        remove.textContent = "✕";
        remove.setAttribute("aria-label", "Remove " + f.name);
        remove.addEventListener("click", () => { files.splice(i, 1); sync(); });
        wrap.append(img, remove);
        box.append(wrap);
      });
    }
    input.addEventListener("change", () => {
      files = files.concat(Array.from(input.files)).slice(0, MAX);  // picking again adds to the ones already chosen
      sync();
    });
  });
})();
