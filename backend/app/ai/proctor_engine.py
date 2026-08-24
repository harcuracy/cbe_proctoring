import cv2
from app.ai import status
from app.ai.face_detector import detect_faces
from app.ai.eye_tracker import track_eyes
from app.ai.head_pose import detect_head_pose
from app.ai.object_detector import detect_objects

from app.ai.dashboard_overlay import draw_dashboard
from app.ai.suspicious_score import get_score


def run_proctor():

    cap = cv2.VideoCapture(0)

    if not cap.isOpened():
        print("Unable to access webcam.")
        return

    print("===================================")
    print(" AI Exam Proctor Engine Started")
    print(" Press Q or ESC to Quit")
    print("===================================")

    while True:

        success, frame = cap.read()

        if not success:
            break

        # ----------------------------
        # AI Modules
        # ----------------------------

        frame = detect_faces(frame)
        frame = track_eyes(frame)
        frame = detect_head_pose(frame)
        frame = detect_objects(frame)

        # ----------------------------
        # Dashboard Overlay
        # (Temporary placeholder values)
        # ----------------------------

        frame = draw_dashboard(
            frame,
            face_count=status.face_count,
            eye_status=status.eye_status,
            head_status=status.head_status,
            phone_detected=status.phone_detected,
            score=get_score()
        )

        # ----------------------------
        # Project Title
        # ----------------------------

        cv2.putText(
            frame,
            "AI Exam Proctoring System",
            (20, 270),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.8,
            (0, 255, 0),
            2
        )

        cv2.imshow("AI Proctor Engine", frame)

        key = cv2.waitKey(1) & 0xFF

        if key == ord("q") or key == 27:
            break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    run_proctor()