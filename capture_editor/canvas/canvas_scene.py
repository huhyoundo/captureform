from PyQt6.QtWidgets import QGraphicsScene, QGraphicsSceneMouseEvent
from PyQt6.QtGui import QImage, QPainter, QPixmap
from PyQt6.QtCore import QPoint, pyqtSignal

class EditorScene(QGraphicsScene):
    # Signals to communicate with the active tool
    scenePressed = pyqtSignal(QGraphicsSceneMouseEvent)
    sceneMoved = pyqtSignal(QGraphicsSceneMouseEvent)
    sceneReleased = pyqtSignal(QGraphicsSceneMouseEvent)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.base_image_item = None
        self.base_image = None
        self.active_tool = None
        # Bumped whenever a different image is loaded (not when it is edited).
        self.base_revision = 0
        
    def set_base_image(self, image: QImage):
        """배경이 되는 원본 이미지를 설정합니다."""
        self.clear() # 모든 기존 아이템 제거
        # 모자이크가 원본 픽셀을 읽을 수 있도록 원본 이미지를 보관한다.
        self.base_image = image.convertToFormat(QImage.Format.Format_ARGB32)
        pixmap = QPixmap.fromImage(image)
        self.base_image_item = self.addPixmap(pixmap)
        self.base_image_item.setZValue(-1000) # 가장 뒤로
        self.setSceneRect(self.base_image_item.boundingRect())
        self.base_revision += 1

    def replace_base_image(self, image: QImage):
        """Swap in an edited version of the same image, keeping every annotation."""
        if self.base_image_item is None or image.isNull():
            return
        self.base_image = image.convertToFormat(QImage.Format.Format_ARGB32)
        self.base_image_item.setPixmap(QPixmap.fromImage(self.base_image))
        self.update()

    def paint_base_patch(self, top_left: QPoint, patch: QImage):
        """Live preview while a brush stroke is in progress (display only)."""
        if self.base_image_item is None or patch.isNull():
            return
        pixmap = self.base_image_item.pixmap()
        painter = QPainter(pixmap)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.drawImage(top_left, patch)
        painter.end()
        self.base_image_item.setPixmap(pixmap)

    def pointer_left(self):
        handler = getattr(self.active_tool, "pointer_left", None)
        if handler is not None:
            handler()
        
    def set_active_tool(self, tool):
        self.active_tool = tool
        
    def mousePressEvent(self, event: QGraphicsSceneMouseEvent):
        if self.active_tool and self.active_tool.handle_press(event):
            return # 도구가 이벤트를 처리함
        super().mousePressEvent(event)
        
    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent):
        if self.active_tool and self.active_tool.handle_move(event):
            return
        super().mouseMoveEvent(event)
        
    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent):
        if self.active_tool and self.active_tool.handle_release(event):
            return
        super().mouseReleaseEvent(event)
