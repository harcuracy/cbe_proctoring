from fastapi import (
    APIRouter,
    UploadFile,
    File,
    HTTPException,
)

from app.ai.suspicious_score import get_score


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
    try:

        contents = await frame.read()

        if not contents:
            raise HTTPException(
                status_code=400,
                detail="Empty camera frame received",
            )

        # Heavy modules are imported only when
        # camera analysis is actually requested.
        import cv2
        import numpy as np

        from app.ai.proctor_engine import process_frame


        np_array = np.frombuffer(
            contents,
            np.uint8,
        )


        image = cv2.imdecode(
            np_array,
            cv2.IMREAD_COLOR,
        )


        if image is None:
            raise HTTPException(
                status_code=400,
                detail="Unable to decode camera frame",
            )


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