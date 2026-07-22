import pycc
import numpy as np
import tkinter as tk
from tkinter import messagebox, ttk
import threading

# Global dictionary to store backups of original RGB data
# Structure: { cloud_unique_id: numpy_array_of_original_colors }
color_backups = {}

# --- FAST VECTORIZED COLOR CONVERSIONS AND TWEAKS (PURE NUMPY) ---

def rgb_to_hsv_vectorized(rgb):
    """Converts an Nx3 numpy array of RGB values [0.0, 1.0] to HSV."""
    r, g, b = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    max_c = np.max(rgb, axis=1)
    min_c = np.min(rgb, axis=1)
    delta = max_c - min_c

    v = max_c
    s = np.zeros_like(max_c)
    non_zero_max = max_c != 0
    s[non_zero_max] = delta[non_zero_max] / max_c[non_zero_max]

    h = np.zeros_like(max_c)
    delta_nonzero = delta != 0
    
    idx_r = (max_c == r) & delta_nonzero
    idx_g = (max_c == g) & delta_nonzero
    idx_b = (max_c == b) & delta_nonzero

    h[idx_r] = (g[idx_r] - b[idx_r]) / delta[idx_r] % 6
    h[idx_g] = (b[idx_g] - r[idx_g]) / delta[idx_g] + 2
    h[idx_b] = (r[idx_b] - g[idx_b]) / delta[idx_b] + 4
    h /= 6.0

    return np.stack([h, s, v], axis=-1)

def hsv_to_rgb_vectorized(hsv):
    """Converts an Nx3 numpy array of HSV values [0.0, 1.0] back to RGB."""
    h, s, v = hsv[:, 0] * 6.0, hsv[:, 1], hsv[:, 2]
    i = np.floor(h).astype(int)
    f = h - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))

    idx = i % 6
    rgb = np.zeros((len(hsv), 3))
    
    rgb[idx == 0] = np.stack([v[idx == 0], t[idx == 0], p[idx == 0]], axis=-1)
    rgb[idx == 1] = np.stack([q[idx == 1], v[idx == 1], p[idx == 1]], axis=-1)
    rgb[idx == 2] = np.stack([p[idx == 2], v[idx == 2], t[idx == 2]], axis=-1)
    rgb[idx == 3] = np.stack([p[idx == 3], q[idx == 3], v[idx == 3]], axis=-1)
    rgb[idx == 4] = np.stack([t[idx == 4], p[idx == 4], v[idx == 4]], axis=-1)
    rgb[idx == 5] = np.stack([v[idx == 5], p[idx == 5], q[idx == 5]], axis=-1)
    
    return rgb

def tweak_colors_fast(colors, exposure, brightness, contrast, gamma, saturation):
    tweak = colors.astype(np.float64) / 255.0
    
    # 1. Saturation
    if saturation != 1.0:
        hsv = rgb_to_hsv_vectorized(tweak)
        hsv[:, 1] = np.clip(hsv[:, 1] * saturation, 0.0, 1.0)
        tweak = hsv_to_rgb_vectorized(hsv)

    # 2. Exposure
    if exposure != 0.0:
        tweak *= (2.0 ** exposure)
        
    # 3. Brightness
    if brightness != 0.0:
        tweak += brightness
        
    # 4. Contrast
    if contrast != 1.0:
        tweak = (tweak - 0.5) * contrast + 0.5
        
    tweak = np.clip(tweak, 0.0, 1.0)
    
    # 5. Gamma
    if gamma != 1.0 and gamma > 0:
        tweak = np.power(tweak, 1.0 / gamma)
        
    return (np.clip(tweak, 0.0, 1.0) * 255.0).astype(np.uint8)

def color_match_transfer_fast(source_colors, ref_colors):
    src_f = source_colors.astype(np.float64)
    ref_f = ref_colors.astype(np.float64)
    
    src_mean = np.mean(src_f, axis=0)
    src_std = np.std(src_f, axis=0)
    ref_mean = np.mean(ref_f, axis=0)
    ref_std = np.std(ref_f, axis=0)
    
    src_std[src_std == 0] = 1.0
    
    matched = (src_f - src_mean) * (ref_std / src_std) + ref_mean
    return np.clip(matched, 0, 255).astype(np.uint8)

# --- COMPATIBILITY & HELPER FUNCTIONS ---

def get_colors_safely(cloud):
    if hasattr(cloud, 'getAttrib'):
        return cloud.getAttrib('colors')
    elif hasattr(cloud, 'colors'):
        return cloud.colors()
    else:
        return np.asarray(cloud.getColors())

def write_colors_safely(cloud, new_colors):
    if hasattr(cloud, 'setAttrib'):
        cloud.setAttrib('colors', new_colors)
    else:
        np.copyto(get_colors_safely(cloud), new_colors)

def refresh_view():
    if hasattr(pycc, 'GetInstance'):
        pycc.GetInstance().refreshAllViews()
    else:
        pycc.RefreshAll()

def get_active_clouds():
    selected = []
    if hasattr(pycc, 'GetSelectedEntities'):
        selected = pycc.GetSelectedEntities()
    elif hasattr(pycc, 'GetInstance'):
        instance = pycc.GetInstance()
        if hasattr(instance, 'getSelectedEntities'):
            selected = instance.getSelectedEntities()
    return [ent for ent in selected if isinstance(ent, pycc.ccPointCloud) and ent.hasColors()]

def get_cloud_id(cloud):
    return id(cloud)

# --- ASYNCHRONOUS EXECUTOR & UI UPDATES ---

def reset_ui(status_label, progress_bar, message, color="green"):
    """Safely stops the progress bar and updates the status label."""
    progress_bar.stop()
    progress_bar.pack_forget()
    status_label.config(text=message, fg=color)

def run_async_task(task_func, status_label, progress_bar, root, success_message):
    """Runs calculation in background so GUI does not freeze, keeping window open afterwards."""
    progress_bar.pack(fill="x", padx=10, pady=5)
    progress_bar.start(10)
    status_label.config(text="Processing... Please wait.", fg="blue")
    root.update()

    def worker():
        try:
            task_func()
            # Task finished successfully: update UI on main thread without destroying window
            root.after(0, lambda: reset_ui(status_label, progress_bar, success_message, "green"))
        except Exception as e:
            root.after(0, lambda: reset_ui(status_label, progress_bar, f"Error: {str(e)}", "red"))

    threading.Thread(target=worker, daemon=True).start()

# --- ACTION HANDLERS ---

def backup_original_colors(cloud):
    cloud_id = get_cloud_id(cloud)
    if cloud_id not in color_backups:
        color_backups[cloud_id] = np.copy(get_colors_safely(cloud))
        print(f"Original colors backed up for cloud ID: {cloud_id}")

def handle_color_match(target_idx, ref_idx, clouds, status_label, progress_bar, root):
    if target_idx == ref_idx:
        messagebox.showerror("Error", "Target cloud and Reference cloud cannot be the same file!")
        return

    def task():
        target_cloud = clouds[target_idx]
        ref_cloud = clouds[ref_idx]
        
        backup_original_colors(target_cloud)
        
        target_colors = get_colors_safely(target_cloud)
        ref_colors = get_colors_safely(ref_cloud)
        
        new_colors = color_match_transfer_fast(target_colors, ref_colors)
        
        write_colors_safely(target_cloud, new_colors)
        target_cloud.invalidateBoundingBox()
        refresh_view()

    run_async_task(task, status_label, progress_bar, root, "Success! Color match applied.")

def handle_manual_tweaks(entries, target_idx, clouds, status_label, progress_bar, root):
    try:
        exposure = float(entries['Exposure'].get())
        brightness = float(entries['Brightness'].get())
        contrast = float(entries['Contrast'].get())
        gamma = float(entries['Gamma'].get())
        saturation = float(entries['Saturation'].get())
    except ValueError:
        messagebox.showerror("Error", "Please enter valid numeric values.")
        return

    def task():
        target_cloud = clouds[target_idx]
        
        backup_original_colors(target_cloud)
        
        colors = get_colors_safely(target_cloud)
        new_colors = tweak_colors_fast(colors, exposure, brightness, contrast, gamma, saturation)
        
        write_colors_safely(target_cloud, new_colors)
        target_cloud.invalidateBoundingBox()
        refresh_view()

    run_async_task(task, status_label, progress_bar, root, "Success! Manual tweaks applied.")

def handle_undo(target_idx, clouds, status_label):
    target_cloud = clouds[target_idx]
    cloud_id = get_cloud_id(target_cloud)
    
    if cloud_id in color_backups:
        original_colors = color_backups[cloud_id]
        write_colors_safely(target_cloud, original_colors)
        target_cloud.invalidateBoundingBox()
        refresh_view()
        
        # Remove backup from RAM to free memory
        del color_backups[cloud_id]
        status_label.config(text="Original colors restored!", fg="green")
    else:
        status_label.config(text="No changes recorded for this cloud yet.", fg="red")

# --- GUI WINDOW ---

def create_dialog():
    clouds = get_active_clouds()
    
    if not clouds:
        root_err = tk.Tk()
        root_err.withdraw()
        messagebox.showwarning("No Selection", "Please select at least 1 point cloud with RGB colors in the DB Tree first.")
        root_err.destroy()
        return

    cloud_names = [c.getName() if hasattr(c, 'getName') else f"Cloud {i}" for i, c in enumerate(clouds)]

    root = tk.Tk()
    root.title("CloudCompare RGB Tool Pro")
    root.attributes('-topmost', True)
    root.geometry("450x600")

    # Target selection frame
    frame_select = tk.LabelFrame(root, text=" 1. Select Target Cloud ", padx=10, pady=5)
    frame_select.pack(fill="x", padx=10, pady=5)
    target_combo = ttk.Combobox(frame_select, values=cloud_names, state="readonly")
    target_combo.pack(fill="x", pady=5)
    target_combo.current(0)

    # Progress and Status info (Dynamic)
    status_label = tk.Label(root, text="Ready", fg="black")
    status_label.pack(pady=5)
    progress_bar = ttk.Progressbar(root, mode="indeterminate")

    # Color matching frame
    frame_match = tk.LabelFrame(root, text=" 2a. Color Match (Color Transfer) ", padx=10, pady=5)
    frame_match.pack(fill="x", padx=10, pady=5)
    
    if len(clouds) >= 2:
        ref_combo = ttk.Combobox(frame_match, values=cloud_names, state="readonly")
        ref_combo.pack(fill="x", pady=5)
        ref_combo.current(1)
        
        btn_match = tk.Button(
            frame_match, text="Match Colors with Reference", bg="#2ecc71", fg="black",
            command=lambda: handle_color_match(
                target_combo.current(), ref_combo.current(), clouds, 
                status_label, progress_bar, root
            )
        )
        btn_match.pack(fill="x", pady=5)
    else:
        tk.Label(frame_match, text="Select at least 2 clouds to enable Color Matching.", fg="gray").pack()

    # Manual adjustments frame
    frame_manual = tk.LabelFrame(root, text=" 2b. Manual Color Tweaks ", padx=10, pady=5)
    frame_manual.pack(fill="x", padx=10, pady=5)
    
    fields = {
        'Exposure': '0.0', 
        'Brightness': '0.0', 
        'Contrast': '1.0', 
        'Gamma': '1.0',
        'Saturation': '1.0'
    }
    entries = {}
    
    for field, default_val in fields.items():
        row = tk.Frame(frame_manual)
        tk.Label(row, width=12, text=field, anchor='w').pack(side=tk.LEFT)
        ent = tk.Entry(row, width=10)
        ent.insert(0, default_val)
        ent.pack(side=tk.RIGHT)
        row.pack(side=tk.TOP, fill="x", pady=2)
        entries[field] = ent
        
    btn_manual = tk.Button(
        frame_manual, text="Apply Manual Adjustments", bg="#3498db", fg="black",
        command=lambda: handle_manual_tweaks(
            entries, target_combo.current(), clouds, 
            status_label, progress_bar, root
        )
    )
    btn_manual.pack(fill="x", pady=5)

    # --- UNDO / RESTORE SECTION ---
    frame_undo = tk.LabelFrame(root, text=" 3. Emergency / Restore Original ", padx=10, pady=5)
    frame_undo.pack(fill="x", padx=10, pady=5)
    
    btn_undo = tk.Button(
        frame_undo, 
        text="Restore Original Colors (Undo Selected Target)", 
        bg="#e74c3c", 
        fg="black", 
        command=lambda: handle_undo(target_combo.current(), clouds, status_label)
    )
    btn_undo.pack(fill="x", pady=5)

    root.mainloop()

if __name__ == "__main__":
    create_dialog()