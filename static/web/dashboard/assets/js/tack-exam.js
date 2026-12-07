// Wait for the DOM to fully load
document.addEventListener('DOMContentLoaded', () => {
    const startButton = document.getElementById('startButton');
    const initialDiv = document.getElementById('initialDiv');
    const examForm = document.getElementById('examForm');
    const timerDisplay = document.getElementById('timer');
    const examFormElement = document.getElementById('examFormElement');
    const assessmentsUrl = examFormElement
        ? examFormElement.dataset.assessmentsUrl
        : '';
    let timeLeft = 600; // 10 minutes in seconds
    let timerInterval;
    let completionStarted = false;
    let navigationStarted = false;

    function navigateToAssessments() {
        if (completionStarted || navigationStarted || !assessmentsUrl) {
            return;
        }

        navigationStarted = true;
        exitFullScreen();
        window.location.href = assessmentsUrl;
    }

    function submitExam() {
        if (!examFormElement || completionStarted) {
            return;
        }

        clearInterval(timerInterval);
        if (typeof examFormElement.requestSubmit === 'function') {
            examFormElement.requestSubmit();
        } else {
            completionStarted = true;
            examFormElement.submit();
        }
    }

    // Function to start the exam
    function startExam(event) {
        event.preventDefault(); // Prevent default behavior
        console.log("Start Exam button clicked!");

        // Hide initial div and show exam form
        if (initialDiv && examForm) {
            initialDiv.style.display = 'none';
            examForm.style.display = 'block';

            // Start timer
            timerInterval = setInterval(updateTimer, 1000);

            // Enter full-screen mode
            requestFullScreen(document.documentElement);
        } else {
            console.error("Initial Div or Exam Form not found.");
        }
    }

    // Function to update the timer
    function updateTimer() {
        const minutes = Math.floor(timeLeft / 60);
        const seconds = timeLeft % 60;

        timerDisplay.textContent = `${minutes.toString().padStart(2, '0')}:${seconds
            .toString()
            .padStart(2, '0')}`;

        if (timeLeft <= 0) {
            clearInterval(timerInterval);
            timerDisplay.textContent = '00:00';
            alert('Exam time is over. Submitting your answers.');
            submitExam();
            exitFullScreen();
        } else {
            timeLeft--;
        }
    }

    // Full-screen mode handler
    function requestFullScreen(element) {
        if (element.requestFullscreen) {
            element.requestFullscreen();
        } else if (element.webkitRequestFullscreen) {
            element.webkitRequestFullscreen(); // Safari
        } else if (element.msRequestFullscreen) {
            element.msRequestFullscreen(); // IE/Edge
        } else {
            console.error("Full-screen not supported.");
        }
    }

    // Exit full-screen mode
    function exitFullScreen() {
        if (document.exitFullscreen) {
            document.exitFullscreen();
        } else if (document.webkitExitFullscreen) {
            document.webkitExitFullscreen(); // Safari
        } else if (document.msExitFullscreen) {
            document.msExitFullscreen(); // IE/Edge
        }
    }

    // Event listener for form submission
    if (examFormElement) {
        examFormElement.addEventListener('submit', (event) => {
            if (completionStarted) {
                event.preventDefault();
                return;
            }

            completionStarted = true;
            clearInterval(timerInterval); // Stop the timer
        });
    }

    // Handle visibility changes
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden' && !completionStarted) {
            alert('You left the exam. Redirecting to the assessments page.');
            navigateToAssessments();
        }
    });

    // Detect if full-screen is exited
    document.addEventListener('fullscreenchange', () => {
        if (!document.fullscreenElement && !completionStarted && !navigationStarted) {
            alert('You exited full-screen mode. Redirecting to the assessments page.');
            navigateToAssessments();
        }
    });

    // Add event listener to start button
    if (startButton) {
        console.log("Start button found in DOM.");
        startButton.addEventListener('click', startExam);
    } else {
        console.error("Start button not found in the DOM.");
    }
});
