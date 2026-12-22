from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen, QUndoCommand
from PyQt6.QtWidgets import QGraphicsItem, QGraphicsSceneMouseEvent

from capture_editor.tools.base_tool import BaseTool
from capture_editor.utils.liquify import (
    DEFAULT_BRUSH_SIZE,
    DEFAULT_STRENGTH,
    LiquifyEngine,
)

MODE_PUSH = "push"
MODE_RESTORE = "restore"


class BrushRing(QGraphicsItem):
    """Circle that shows the brush size under the cursor (never exported)."""

    is_ui_overlay = True

    def __init__(self):
        super().__init__()
        self.radius = DEFAULT_BRUSH_SIZE / 2.0
        self.setZValue(10000)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setAcceptHoverEvents(False)

    def set_radius(self, radius: float) -> None:
        if radius != self.radius:
            self.prepareGeometryChange()
            self.radius = radius

    def boundingRect(self) -> QRectF:
        r = self.radius + 3.0
        return QRectF(-r, -r, r * 2, r * 2)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for color, width in ((QColor(0, 0, 0, 170), 3.0), (QColor(255, 255, 255, 235), 1.2)):
            pen = QPen(color, width)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawEllipse(QPointF(0, 0), self.radius, self.radius)
        pen = QPen(QColor(255, 255, 255, 235), 1.2)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawLine(QPointF(-3, 0), QPointF(3, 0))
        painter.drawLine(QPointF(0, -3), QPointF(0, 3))


class LiquifyCommand(QUndoCommand):
    """One brush stroke: the displacement map of its box before and after."""

    def __init__(self, tool: "LiquifyTool", revision: int, rect: QRect, before, after, text: str):
        super().__init__(text)
        self.tool = tool
        self.revision = revision
        self.rect = rect
        self.before = before
        self.after = after
        self._applied = True  # the stroke is already on screen when pushed

    def _apply(self, data) -> None:
        engine = self.tool.engine_for(self.revision)
        if engine is None:  # another image was loaded since this stroke
            return
        engine.apply_snapshot(self.rect, data)
        self.tool.commit_base_image()

    def redo(self) -> None:
        if self._applied:
            return
        self._apply(self.after)
        self._applied = True

    def undo(self) -> None:
        if not self._applied:
            return
        self._apply(self.before)
        self._applied = False


class LiquifyTool(BaseTool):
    """Photoshop-style liquify: drag to push pixels, or brush to restore them."""

    def __init__(self, scene, history_stack):
        super().__init__(scene, history_stack)
        self.current_size = DEFAULT_BRUSH_SIZE  # brush diameter in image pixels
        self.current_strength = DEFAULT_STRENGTH  # 1..100
        self.current_mode = MODE_PUSH
        self._engine: LiquifyEngine | None = None
        self._engine_revision = -1
        self._ring: BrushRing | None = None
        self._ring_revision = -1
        self._last: QPointF | None = None
        self._stroke_rect = QRect()
        self._stroke_before = None

    # -- engine / scene sync ---------------------------------------------
    def _revision(self) -> int:
        return int(getattr(self.scene, "base_revision", 0))

    def engine_for(self, revision: int) -> LiquifyEngine | None:
        if self._engine is not None and self._engine_revision == revision == self._revision():
            return self._engine
        return None

    def _ensure_engine(self) -> LiquifyEngine | None:
        base = getattr(self.scene, "base_image", None)
        if base is None or base.isNull():
            return None
        if self._engine is None or self._engine_revision != self._revision():
            self._engine = LiquifyEngine(base)
            self._engine_revision = self._revision()
        return self._engine

    def commit_base_image(self) -> None:
        """Hand the warped image to the scene (mosaic and export read it)."""
        if self._engine is not None:
            self.scene.replace_base_image(self._engine.output_image())

    def can_reset(self) -> bool:
        engine = self.engine_for(self._revision())
        return engine is not None and engine.has_warp()

    def reset_all(self) -> None:
        engine = self.engine_for(self._revision())
        if engine is None or not engine.has_warp():
            return
        rect = QRect(0, 0, engine.width, engine.height)
        before = engine.snapshot(rect)
        engine.reset()
        self.commit_base_image()
        self.history_stack.push(
            LiquifyCommand(self, self._engine_revision, rect, before, engine.snapshot(rect), "Liquify Reset")
        )

    # -- brush ring -------------------------------------------------------
    def _ensure_ring(self) -> BrushRing:
        if self._ring is None or self._ring_revision != self._revision():
            # scene.clear() on image load deletes the old ring.
            self._ring = BrushRing()
            self._ring_revision = self._revision()
            self.scene.addItem(self._ring)
        self._ring.set_radius(self.current_size / 2.0)
        return self._ring

    def refresh_ring(self) -> None:
        if self.is_active and self._ring is not None and self._ring_revision == self._revision():
            self._ring.set_radius(self.current_size / 2.0)
            self._ring.update()

    def pointer_left(self) -> None:
        if self._ring is not None and self._ring_revision == self._revision():
            self._ring.setVisible(False)

    def deactivate(self):
        super().deactivate()
        if self._ring is not None and self._ring_revision == self._revision():
            self._ring.setVisible(False)
        self._last = None

    # -- strokes ----------------------------------------------------------
    def _strength(self) -> float:
        return max(0.01, min(1.0, self.current_strength / 100.0))

    def _grow_stroke(self, engine: LiquifyEngine, box: QRect) -> None:
        """Keep the pre-stroke displacement of every pixel the stroke touches."""
        box = box.intersected(QRect(0, 0, engine.width, engine.height))
        if box.isEmpty():
            return
        if self._stroke_rect.isEmpty():
            self._stroke_rect = QRect(box)
            self._stroke_before = engine.snapshot(box)
            return
        union = self._stroke_rect.united(box)
        if union == self._stroke_rect:
            return
        # Pixels outside the old rect are still untouched, so the current
        # map is their "before"; the old rect keeps its saved copy.
        grown = engine.snapshot(union)
        ox = self._stroke_rect.left() - union.left()
        oy = self._stroke_rect.top() - union.top()
        grown[oy : oy + self._stroke_rect.height(), ox : ox + self._stroke_rect.width()] = self._stroke_before
        self._stroke_rect = union
        self._stroke_before = grown

    def _brush_box(self, a: QPointF, b: QPointF) -> QRect:
        r = self.current_size / 2.0 + 2.0
        return QRectF(
            min(a.x(), b.x()) - r,
            min(a.y(), b.y()) - r,
            abs(a.x() - b.x()) + r * 2,
            abs(a.y() - b.y()) + r * 2,
        ).toAlignedRect()

    def handle_press(self, event: QGraphicsSceneMouseEvent) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        engine = self._ensure_engine()
        if engine is None:
            return False
        self._last = event.scenePos()
        self._stroke_rect = QRect()
        self._stroke_before = None
        if self.current_mode == MODE_RESTORE:
            self._step(engine, self._last, self._last)
        return True

    def _step(self, engine: LiquifyEngine, prev: QPointF, pos: QPointF) -> None:
        self._grow_stroke(engine, self._brush_box(prev, pos))
        radius = self.current_size / 2.0
        if self.current_mode == MODE_RESTORE:
            dirty = engine.restore(pos.x(), pos.y(), radius, self._strength())
        else:
            dirty = engine.push(prev.x(), prev.y(), pos.x(), pos.y(), radius, self._strength())
        if not dirty.isEmpty():
            self.scene.paint_base_patch(QPoint(dirty.left(), dirty.top()), engine.patch_image(dirty))

    def handle_move(self, event: QGraphicsSceneMouseEvent) -> bool:
        pos = event.scenePos()
        if getattr(self.scene, "base_image", None) is not None:
            ring = self._ensure_ring()
            ring.setPos(pos)
            ring.setVisible(True)
        if self._last is None:
            return False
        engine = self.engine_for(self._engine_revision)
        if engine is None:
            self._last = None
            return False
        self._step(engine, self._last, pos)
        self._last = pos
        return True

    def handle_release(self, event: QGraphicsSceneMouseEvent) -> bool:
        if event.button() != Qt.MouseButton.LeftButton or self._last is None:
            return False
        self._last = None
        engine = self.engine_for(self._engine_revision)
        if engine is None or self._stroke_rect.isEmpty() or self._stroke_before is None:
            return True
        after = engine.snapshot(self._stroke_rect)
        if (after == self._stroke_before).all():
            return True
        self.commit_base_image()
        self.history_stack.push(
            LiquifyCommand(
                self, self._engine_revision, QRect(self._stroke_rect), self._stroke_before, after, "Liquify"
            )
        )
        self._stroke_before = None
        self._stroke_rect = QRect()
        return True
