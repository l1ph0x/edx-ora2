"""JSON handlers for the old-style ORA UI"""

import logging

from openedx_events.learning.data import ORASubmissionAnswer, ORASubmissionData
from openedx_events.learning.signals import ORA_SUBMISSION_CREATED
from xblock.core import XBlock
from submissions import api as submissions_api
from openassessment.assessment.errors.peer import (
    PeerAssessmentInternalError,
    PeerAssessmentRequestError,
    PeerAssessmentWorkflowError,
)
from openassessment.assessment.errors.self import SelfAssessmentInternalError, SelfAssessmentRequestError
from openassessment.assessment.errors.staff import StaffAssessmentInternalError, StaffAssessmentRequestError
from openassessment.assessment.errors.student_training import StudentTrainingError
from openassessment.fileupload.exceptions import FileUploadError
from openassessment.workflow.errors import (
    AssessmentWorkflowError,
    AssessmentWorkflowInternalError,
    AssessmentWorkflowRequestError
)
from openassessment.xblock.apis.assessments.errors import (
    ReviewerMustHaveSubmittedException,
    ServerClientUUIDMismatchException,
)
from openassessment.xblock.apis.submissions import submissions_actions
from openassessment.xblock.apis.assessments.peer_assessment_api import peer_assess
from openassessment.xblock.apis.assessments.self_assessment_api import self_assess
from openassessment.xblock.apis.assessments.staff_assessment_api import staff_assess
from openassessment.xblock.apis.assessments.student_training_api import training_assess
from openassessment.xblock.apis.submissions.errors import (
    AnswerTooLongException,
    DeleteNotAllowed,
    DraftSaveException,
    EmptySubmissionError,
    MultipleSubmissionsException,
    OnlyOneFileAllowedException,
    StudioPreviewException,
    SubmissionValidationException,
    SubmitInternalError,
    UnsupportedFileTypeException
)
from openassessment.xblock.staff_area_mixin import require_course_staff
from openassessment.xblock.ui_mixins.legacy.serializers import SaveFilesDescriptionRequestSerializer
from openassessment.xblock.utils.data_conversion import verify_assessment_parameters
from openassessment.xblock.utils.user_data import get_anonymous_user_id

logger = logging.getLogger(__name__)


def _safe_read_file_index(data, default):
    """ Helper for remove_uploaded_file handler """
    file_index = data.get("filenum", default)
    try:
        file_index = int(file_index)
    except ValueError:
        file_index = default
    return file_index


class LegacyHandlersMixin:
    """
    Exposes actions (@XBlock.json_handlers) used in our legacy ORA UI
    """

    def send_ora_submission_created_event(self, submission: dict) -> None:
        """
        Send an event when a submission is created.

        Args:
            submission (dict): The submission data
        """
        # This import is here to avoid a circular import
        from openassessment.xblock.openassessmentblock import OpenAssessmentBlock

        file_downloads = OpenAssessmentBlock.get_download_urls_from_submission(submission)
        file_urls = [file_download.get("download_url") for file_download in file_downloads]
        answer = submission.get("answer", {})
        # .. event_implemented_name: ORA_SUBMISSION_CREATED
        ORA_SUBMISSION_CREATED.send_event(
            submission=ORASubmissionData(
                uuid=submission.get("uuid"),
                anonymous_user_id=get_anonymous_user_id(self.runtime.service(self, "user")),
                location=str(self.location),
                attempt_number=submission.get("attempt_number"),
                created_at=submission.get("created_at"),
                submitted_at=submission.get("submitted_at"),
                answer=ORASubmissionAnswer(
                    parts=answer.get("parts"),
                    file_keys=answer.get("file_keys"),
                    file_descriptions=answer.get("files_descriptions"),
                    file_names=answer.get("files_names"),
                    file_sizes=answer.get("files_sizes"),
                    file_urls=file_urls,
                ),
            )
        )

    # Submissions

    @XBlock.json_handler
    def submit(self, data, suffix=""):  # pylint: disable=unused-argument
        """Submit a response for the student provided in data['submission']"""
        if "submission" not in data:
            return (
                False,
                "EBADARGS",
                self.config_data.translate('"submission" აუცილებელია პასუხის წარსადგენად.'),
            )
        try:
            submission = submissions_actions.submit(
                data["submission"],
                self.config_data,
                self.submission_data,
                self.workflow_data
            )
            self.send_ora_submission_created_event(submission)
            return (
                True,
                submission.get("student_item"),
                submission.get("attempt_number")
            )
        except SubmissionValidationException as e:
            return False, 'EBADARGS', str(e)
        except StudioPreviewException:
            status_text = self.config_data.translate(
                'პასუხის წარსადგენად ნახეთ ეს კომპონენტი წინასწარი გადახედვის ან ცოცხალ რეჟიმში.'
            )
            return False, 'ENOPREVIEW', status_text
        except MultipleSubmissionsException:
            status_text = self.config_data.translate('რამდენიმეჯერ წარდგენა ნებადართული არ არის.')
            return False, 'ENOMULTI', status_text
        except AnswerTooLongException:
            max_size = f"({int(submissions_api.Submission.MAXSIZE / 1024)} KB)"
            base_error = self.config_data.translate("პასუხი აჭარბებს მაქსიმალურ დასაშვებ ზომას.")
            extra_info = self.config_data.translate(
                "შენიშვნა: თუ გაქვთ მართლწერის ან გრამატიკის შემოწმების ბრაუზერის გაფართოება, "
                "სცადეთ მისი გამორთვა, გვერდის განახლება და პასუხის ხელახლა შეყვანა წარდგენამდე."
            )
            status_text = f"{base_error} {max_size} {extra_info}"
            return False, 'EANSWERLENGTH', status_text
        except submissions_api.SubmissionRequestError:
            status_text = self.config_data.translate(
                'წარდგენის API-მ დააფიქსირა არასწორი მოთხოვნის შეცდომა პასუხის წარდგენისას'
            )
            return False, 'EBADFORM', status_text
        except EmptySubmissionError:
            status_text = self.config_data.translate(
                'პასუხი არ შეიძლება იყოს ცარიელი. '
                'გთხოვთ განაახლოთ გვერდი და სცადოთ თავიდან.'
            )
            return False, 'EEMPTYSUB', status_text
        except SubmitInternalError:
            status_text = self.config_data.translate('API-მ დააბრუნა დაუკლასიფიცირებელი გამონაკლისი.')
            return False, 'EUNKNOWN', status_text

    @XBlock.json_handler
    def save_submission(self, data, suffix=""):  # pylint: disable=unused-argument
        """Save a draft response for the student under data['submission']"""
        if 'submission' not in data:
            return {
                'success': False,
                'msg': self.config_data.translate("წარდგენის მონაცემები დაკარგულია. გთხოვთ დაუკავშირდეთ მხარდაჭერის ჯგუფს.")
            }
        student_submission_data = data['submission']
        try:
            submissions_actions.save_submission_draft(student_submission_data, self.config_data, self.submission_data)
        except SubmissionValidationException as exc:
            return {'success': False, 'msg': str(exc)}
        except DraftSaveException:
            return {'success': False, 'msg': self.config_data.translate("გთხოვთ დაუკავშირდეთ მხარდაჭერის ჯგუფს.")}
        else:
            return {'success': True, 'msg': ''}

    # File uploads
    @XBlock.json_handler
    def save_files_descriptions(self, data, suffix=""):  # pylint: disable=unused-argument
        serializer = SaveFilesDescriptionRequestSerializer(data=data)
        if not serializer.is_valid():
            return {
                'success': False,
                'msg': self.config_data.translate('ფაილის აღწერილობები არ იყო წარდგენილი.'),
            }

        try:
            submissions_actions.append_file_data(
                serializer.validated_data['fileMetadata'],
                self.config_data,
                self.submission_data,
            )
        except FileUploadError:
            return {
                'success': False,
                'msg': self.config_data.translate("ფაილების მეტამონაცემების შენახვა ვერ მოხერხდა.")
            }
        else:
            return {'success': True, 'msg': ''}

    @XBlock.json_handler
    def upload_url(self, data, suffix=""):  # pylint: disable=unused-argument
        if "contentType" not in data or "filename" not in data:
            return {
                "success": False,
                "msg": self.config_data.translate("თქვენი ფაილის ატვირთვისას მოხდა შეცდომა."),
            }
        file_index = _safe_read_file_index(data, 0)
        try:
            url = submissions_actions.get_upload_url(
                data['contentType'],
                data['filename'],
                file_index,
                self.config_data,
                self.submission_data,
            )
        except OnlyOneFileAllowedException:
            return {
                "success": False,
                "msg": self.config_data.translate("ამ დავალებისთვის ნებადართულია მხოლოდ ერთი ფაილის ატვირთვა."),
            }
        except UnsupportedFileTypeException:
            return {
                "success": False,
                "msg": self.config_data.translate(
                    "ფაილის ატვირთვა ვერ მოხერხდა: ფაილის ტიპი მხარდაჭერილი არ არის. "
                    "მხოლოდ მხარდაჭერილი ფაილის ტიპების ატვირთვაა შესაძლებელი. "
                    "კითხვების შემთხვევაში, გთხოვთ მიმართოთ კურსის გუნდს."
                ),
            }

        except FileUploadError:
            return {
                "success": False,
                "msg": self.config_data.translate("ატვირთვის URL-ის მიღების შეცდომა."),
            }
        else:
            return {'success': True, 'url': url}

    @XBlock.json_handler
    def download_url(self, data, suffix=""):  # pylint: disable=unused-argument
        file_index = _safe_read_file_index(data, 0)
        file_url = self.submission_data.files.get_download_url(file_index)
        return {"success": True, "url": file_url}

    @XBlock.json_handler
    def remove_uploaded_file(self, data, suffix=""):  # pylint: disable=unused-argument
        file_index = _safe_read_file_index(data, -1)
        try:
            submissions_actions.remove_uploaded_file(file_index, self.config_data, self.submission_data, )
        except (FileUploadError, DeleteNotAllowed):
            return {'success': False}
        else:
            return {'success': True}

    # Assessments
    @XBlock.json_handler
    @verify_assessment_parameters
    def peer_assess(self, data, suffix=""):  # pylint: disable=unused-argument
        """Place a peer assessment into OpenAssessment system"""
        try:
            peer_assess(
                data['options_selected'],
                data['overall_feedback'],
                data['criterion_feedback'],
                self.config_data,
                self.workflow_data,
                self.peer_assessment_data(),
                assessed_submission_uuid=data['submission_uuid'],
            )
        except ReviewerMustHaveSubmittedException:
            return {
                'success': False,
                'msg': self.config_data.translate(
                    'თქვენ უნდა წარადგინოთ პასუხი სანამ შეძლებთ სხვების შეფასებას.'
                )
            }
        except ServerClientUUIDMismatchException:
            return {
                'success': False,
                'msg': self.config_data.translate(
                    'ეს უკუკავშირი უკვე წარდგენილია ან წარდგენა გაუქმებულია.'
                )
            }
        except (PeerAssessmentRequestError, PeerAssessmentWorkflowError, PeerAssessmentInternalError):
            return {
                'success': False,
                'msg': self.config_data.translate('თქვენი სხვების შეფასების წარდგენა ვერ მოხერხდა.')
            }
        except AssessmentWorkflowError:
            return {'success': False, 'msg': self.config_data.translate('სამუშაო ნაკადის სტატუსის განახლება ვერ მოხერხდა.')}
        else:
            return {"success": True, "msg": ""}

    @XBlock.json_handler
    @verify_assessment_parameters
    def self_assess(self, data, suffix=""):  # pylint: disable=unused-argument
        """Create a self-assessment for a submission."""
        def failure_response(reason):
            return {'success': False, 'msg': self.config_data.translate(reason)}

        try:
            self_assess(
                data['options_selected'],
                data['criterion_feedback'],
                data['overall_feedback'],
                self.config_data,
                self.workflow_data,
                self.self_assessment_data,
            )
        except ReviewerMustHaveSubmittedException:
            return failure_response('თქვენ უნდა წარადგინოთ პასუხი სანამ შეძლებთ თვითშეფასების შესრულებას.')
        except (
            SelfAssessmentRequestError,
            AssessmentWorkflowRequestError,
            SelfAssessmentInternalError,
            AssessmentWorkflowInternalError
        ):
            return failure_response('თქვენი თვითშეფასების წარდგენა ვერ მოხერხდა.')
        else:
            return {'success': True, 'msg': ''}

    @XBlock.json_handler
    def training_assess(self, data, suffix=""):  # pylint: disable=unused-argument
        """Compare the scores given by the student with those given by the course author."""
        def failure_response(message):
            return {"success": False, "msg": self.config_data.translate(message)}

        if "options_selected" not in data:
            return failure_response("მოთხოვნაში აკლია options_selected გასაღები.")
        if not isinstance(data["options_selected"], dict):
            return failure_response("options_selected უნდა იყოს ლექსიკონი (dictionary).")

        try:
            corrections = training_assess(data['options_selected'], self.config_data, self.workflow_data)
        except StudentTrainingError:
            return failure_response("თქვენი ქულების შემოწმება ვერ მოხერხდა.")
        except AssessmentWorkflowError:
            return failure_response("სამუშაო ნაკადის სტატუსის განახლება ვერ მოხერხდა.")
        except Exception:  # pylint: disable=broad-except
            return failure_response("მოხდა მოულოდნელი შეცდომა.")

        return {
            "success": True,
            "msg": "",
            "corrections": corrections,
        }

    @XBlock.json_handler
    @require_course_staff("STUDENT_INFO")
    @verify_assessment_parameters
    def staff_assess(self, data, suffix=""):  # pylint: disable=unused-argument
        """Create a staff assessment for a team or individual submission."""
        def failure_response(reason):
            return {'success': False, 'msg': self.config_data.translate(reason)}

        if 'submission_uuid' not in data:
            return failure_response('შესაფასებელი ნამუშევრის ID ვერ მოიძებნა.')

        try:
            staff_assess(
                data['submission_uuid'],
                data['options_selected'],
                data['criterion_feedback'],
                data['overall_feedback'],
                data.get('assess_type', 'regrade'),
                self.config_data,
                self.staff_assessment_data,
            )
        except (StaffAssessmentRequestError, StaffAssessmentInternalError):
            return failure_response('თქვენი გუნდური შეფასების წარდგენა ვერ მოხერხდა.')
        return {'success': True, 'msg': ''}

    # Utils

    @XBlock.json_handler
    def get_student_username(self, data, suffix=""):  # pylint: disable=unused-argument
        """Gets the username of the current student for use in team lookup."""
        anonymous_id = self.xmodule_runtime.anonymous_student_id
        return {"username": self.get_username(anonymous_id)}
