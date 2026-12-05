import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Button } from "../../../components/ui";

export interface CropSelection {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

interface ImageCropperProps {
  file: File;
  selection: CropSelection;
  onChange: (selection: CropSelection) => void;
}

type DragMode = "move" | "n" | "s" | "e" | "w" | "nw" | "ne" | "sw" | "se";

const EDGES: Array<[keyof CropSelection, string]> = [
  ["top", "裁去上方"],
  ["bottom", "裁去下方"],
  ["left", "裁去左侧"],
  ["right", "裁去右侧"],
];

const MIN_SPAN = 20;
const MAX_EDGE = 45;

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, Math.round(value)));
}

export function ImageCropper({ file, selection, onChange }: ImageCropperProps) {
  const [preview, setPreview] = useState("");
  const stageRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<{
    mode: DragMode;
    startX: number;
    startY: number;
    width: number;
    height: number;
    initial: CropSelection;
  } | null>(null);

  useEffect(() => {
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  const setEdge = (edge: keyof CropSelection, value: number) => {
    const opposite = edge === "top" ? "bottom" : edge === "bottom" ? "top" : edge === "left" ? "right" : "left";
    onChange({ ...selection, [edge]: clamp(value, 0, Math.min(MAX_EDGE, 100 - MIN_SPAN - selection[opposite])) });
  };

  const startDrag = (mode: DragMode, event: ReactPointerEvent<HTMLElement>) => {
    const stage = stageRef.current;
    if (!stage) return;
    const rect = stage.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    dragRef.current = {
      mode,
      startX: event.clientX,
      startY: event.clientY,
      width: rect.width,
      height: rect.height,
      initial: { ...selection },
    };
  };

  const moveDrag = (event: ReactPointerEvent<HTMLElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const dxPct = ((event.clientX - drag.startX) / drag.width) * 100;
    const dyPct = ((event.clientY - drag.startY) / drag.height) * 100;
    const { initial, mode } = drag;

    if (mode === "move") {
      const boxW = 100 - initial.left - initial.right;
      const boxH = 100 - initial.top - initial.bottom;
      const nextLeft = clamp(initial.left + dxPct, 0, Math.min(MAX_EDGE, 100 - boxW));
      const nextTop = clamp(initial.top + dyPct, 0, Math.min(MAX_EDGE, 100 - boxH));
      const nextRight = clamp(100 - boxW - nextLeft, 0, MAX_EDGE);
      const nextBottom = clamp(100 - boxH - nextTop, 0, MAX_EDGE);
      onChange({
        top: nextTop,
        bottom: nextBottom,
        left: nextLeft,
        right: nextRight,
      });
      return;
    }

    const next: CropSelection = { ...initial };
    if (mode.includes("n")) {
      next.top = clamp(initial.top + dyPct, 0, Math.min(MAX_EDGE, 100 - MIN_SPAN - initial.bottom));
    }
    if (mode.includes("s")) {
      next.bottom = clamp(initial.bottom - dyPct, 0, Math.min(MAX_EDGE, 100 - MIN_SPAN - initial.top));
    }
    if (mode.includes("w")) {
      next.left = clamp(initial.left + dxPct, 0, Math.min(MAX_EDGE, 100 - MIN_SPAN - initial.right));
    }
    if (mode.includes("e")) {
      next.right = clamp(initial.right - dxPct, 0, Math.min(MAX_EDGE, 100 - MIN_SPAN - initial.left));
    }
    onChange(next);
  };

  const endDrag = () => {
    dragRef.current = null;
  };

  const isCropped = Object.values(selection).some((value) => value > 0);

  return (
    <section className="mistake-cropper" aria-label="裁切错题图片">
      <div className="crop-preview">
        <div className="crop-image-stage" ref={stageRef}>
          {preview && <img src={preview} alt="待识别错题预览" draggable={false} />}
          <div
            className="crop-window"
            style={{
              top: `${selection.top}%`,
              right: `${selection.right}%`,
              bottom: `${selection.bottom}%`,
              left: `${selection.left}%`,
            }}
            onPointerDown={(event) => startDrag("move", event)}
            onPointerMove={moveDrag}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
          >
            <span className="crop-grid" aria-hidden="true" />
            {(["nw", "ne", "sw", "se"] as const).map((corner) => (
              <span
                key={corner}
                className={`crop-handle crop-handle-${corner}`}
                data-testid={`crop-handle-${corner}`}
                onPointerDown={(event) => startDrag(corner, event)}
                onPointerMove={moveDrag}
                onPointerUp={endDrag}
                onPointerCancel={endDrag}
              />
            ))}
          </div>
        </div>
      </div>
      <div className="crop-controls">
        <div className="crop-controls-header">
          <div>
            <strong>拖拽四角调整范围</strong>
            <small>把题目之外的书页、桌面或其他题裁掉，可以提高识别准确率。</small>
          </div>
          {isCropped && (
            <Button variant="quiet" onClick={() => onChange({ top: 0, right: 0, bottom: 0, left: 0 })}>
              重置裁切
            </Button>
          )}
        </div>
        {EDGES.map(([edge, label]) => (
          <label key={edge}>
            <span>{label} {selection[edge]}%</span>
            <input
              type="range"
              min="0"
              max={MAX_EDGE}
              value={selection[edge]}
              onChange={(event) => setEdge(edge, Number(event.target.value))}
              aria-label={label}
            />
          </label>
        ))}
      </div>
    </section>
  );
}

export async function cropImageFile(file: File, selection: CropSelection): Promise<File> {
  if (Object.values(selection).every((value) => value === 0)) return file;
  const bitmap = await createImageBitmap(file);
  const sourceX = Math.round(bitmap.width * selection.left / 100);
  const sourceY = Math.round(bitmap.height * selection.top / 100);
  const sourceWidth = Math.max(1, Math.round(bitmap.width * (100 - selection.left - selection.right) / 100));
  const sourceHeight = Math.max(1, Math.round(bitmap.height * (100 - selection.top - selection.bottom) / 100));
  const canvas = document.createElement("canvas");
  canvas.width = sourceWidth;
  canvas.height = sourceHeight;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("浏览器无法创建图片裁切画布");
  context.drawImage(bitmap, sourceX, sourceY, sourceWidth, sourceHeight, 0, 0, sourceWidth, sourceHeight);
  bitmap.close();
  const blob = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob((result) => result ? resolve(result) : reject(new Error("图片裁切失败")), "image/jpeg", 0.9);
  });
  const stem = file.name.replace(/\.[^.]+$/, "") || "mistake";
  return new File([blob], `${stem}-cropped.jpg`, { type: "image/jpeg" });
}
