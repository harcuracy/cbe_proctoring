import cv2
import numpy as np

from fastapi import (
    APIRouter,
    UploadFile,
    File,
    HTTPException,
)

from app.ai.suspicious_score import get_score
from app.ai.proctor_engine import process_frame


router = APIRouter(
    prefix="/proctor",
    tags=["AI Proctor"],
)


@router.get("/status")
def proctor_status():

    score = get_score()

    return {
        "suspicious_score": score,
        "terminate_exam": score >= 100,
    }


@router.post("/analyze-frame")
async def analyze_frame(
    frame: UploadFile = File(...)
):
    """
    Receive a camera frame from the student's browser
    and run the AI proctoring pipeline.
    """

    try:

        contents = await frame.read()

        if not contents:
            raise HTTPException(
                status_code=400,
                detail="Empty camera frame received",
            )

        # Convert uploaded JPEG bytes -> NumPy array
        np_array = np.frombuffer(
            contents,
            np.uint8,
        )

        # Convert NumPy array -> OpenCV image
        image = cv2.imdecode(
            np_array,
            cv2.IMREAD_COLOR,
        )

        if image is None:
            raise HTTPException(
                status_code=400,
                detail="Unable to decode camera frame",
            )

        # Run AI detection
        _, ai_result = process_frame(image)

        return ai_result

    except HTTPException:
        raise

    except Exception as error:

        print(
            "Frame analysis error:",
            error
        )

        raise HTTPException(
            status_code=500,
            detail="AI frame analysis failed",
        )