// KidBloom Booking Dynamic Flow
document.addEventListener('DOMContentLoaded', () => {
  const childSelect = document.getElementById('bookingChildSelect');
  const vaccineSelect = document.getElementById('bookingVaccineSelect');
  const hospitalTypeGovt = document.getElementById('typeGovt');
  const hospitalTypePrivate = document.getElementById('typePrivate');
  const hospitalSelect = document.getElementById('bookingHospitalSelect');
  const doctorSelect = document.getElementById('bookingDoctorSelect');
  const hospitalInfoBox = document.getElementById('hospitalInfoBox');
  const doctorInfoBox = document.getElementById('doctorInfoBox');

  // Load Vaccines when Child changes
  if (childSelect && vaccineSelect) {
    childSelect.addEventListener('change', () => {
      const childId = childSelect.value;
      if (!childId) return;

      vaccineSelect.innerHTML = '<option value="">-- Loading Due Vaccines... --</option>';
      fetch(`/parent/api/child-vaccines/${childId}`)
        .then(res => res.json())
        .then(data => {
          vaccineSelect.innerHTML = '<option value="">-- Choose Eligible Vaccine --</option>';
          if (data.vaccines.length === 0) {
            vaccineSelect.innerHTML = '<option value="">No pending/missed vaccines found</option>';
            return;
          }
          data.vaccines.forEach(v => {
            const opt = document.createElement('option');
            opt.value = v.vaccine_id;
            opt.textContent = `${v.vaccine_name} (Dose ${v.dose}) [Due: ${v.due_date} - ${v.status}]`;
            vaccineSelect.appendChild(opt);
          });
        })
        .catch(err => {
          console.error(err);
          vaccineSelect.innerHTML = '<option value="">Error loading vaccines</option>';
        });
    });
  }

  // Load Hospitals when Type changes (Govt vs Private)
  function loadHospitals(type) {
    if (!hospitalSelect) return;
    hospitalSelect.innerHTML = '<option value="">-- Loading Hospitals... --</option>';
    if (doctorSelect) doctorSelect.innerHTML = '<option value="">-- Select a Hospital First --</option>';
    if (hospitalInfoBox) hospitalInfoBox.classList.add('d-none');
    if (doctorInfoBox) doctorInfoBox.classList.add('d-none');

    fetch(`/parent/api/hospitals?type=${type}`)
      .then(res => res.json())
      .then(data => {
        hospitalSelect.innerHTML = `<option value="">-- Select ${type} Center / Hospital --</option>`;
        data.hospitals.forEach(h => {
          const opt = document.createElement('option');
          opt.value = h.id;
          opt.textContent = `${h.name} (${h.district})`;
          opt.dataset.address = h.address;
          opt.dataset.phone = h.phone;
          opt.dataset.services = h.services || 'Immunization services';
          opt.dataset.type = h.type;
          hospitalSelect.appendChild(opt);
        });
      })
      .catch(err => console.error(err));
  }

  if (hospitalTypeGovt && hospitalTypePrivate) {
    hospitalTypeGovt.addEventListener('change', () => loadHospitals('Government'));
    hospitalTypePrivate.addEventListener('change', () => loadHospitals('Private'));
  }

  // Load Doctors when Hospital is chosen
  if (hospitalSelect) {
    hospitalSelect.addEventListener('change', () => {
      const hospId = hospitalSelect.value;
      const selectedOption = hospitalSelect.options[hospitalSelect.selectedIndex];

      if (hospitalInfoBox && hospId) {
        document.getElementById('hospNameDisplay').textContent = selectedOption.textContent;
        document.getElementById('hospAddressDisplay').textContent = selectedOption.dataset.address || '';
        document.getElementById('hospPhoneDisplay').textContent = selectedOption.dataset.phone || '';
        document.getElementById('hospServicesDisplay').textContent = selectedOption.dataset.services || '';
        
        const badge = document.getElementById('hospTypeBadge');
        if (badge) {
          badge.textContent = selectedOption.dataset.type;
          badge.className = selectedOption.dataset.type === 'Government' ? 'hospital-badge-govt' : 'hospital-badge-private';
        }
        hospitalInfoBox.classList.remove('d-none');
      }

      if (!hospId || !doctorSelect) return;

      doctorSelect.innerHTML = '<option value="">-- Loading Doctors... --</option>';
      fetch(`/parent/api/doctors/${hospId}`)
        .then(res => res.json())
        .then(data => {
          doctorSelect.innerHTML = '<option value="">-- Select Attending Doctor --</option>';
          if (data.doctors.length === 0) {
            doctorSelect.innerHTML = '<option value="">No doctors currently listed for this center</option>';
            return;
          }
          data.doctors.forEach(d => {
            const opt = document.createElement('option');
            opt.value = d.id;
            opt.textContent = `Dr. ${d.name} (${d.specialization}, ${d.experience} yrs exp)`;
            opt.dataset.days = d.available_days;
            opt.dataset.slots = d.time_slots;
            opt.dataset.qualification = d.qualification;
            doctorSelect.appendChild(opt);
          });
        })
        .catch(err => console.error(err));
    });
  }

  // Show Doctor Info Box
  if (doctorSelect) {
    doctorSelect.addEventListener('change', () => {
      const docId = doctorSelect.value;
      const selectedOption = doctorSelect.options[doctorSelect.selectedIndex];

      if (doctorInfoBox && docId) {
        document.getElementById('docNameDisplay').textContent = selectedOption.textContent;
        document.getElementById('docQualDisplay').textContent = selectedOption.dataset.qualification || '';
        document.getElementById('docDaysDisplay').textContent = selectedOption.dataset.days || '';
        document.getElementById('docSlotsDisplay').textContent = selectedOption.dataset.slots || '';
        doctorInfoBox.classList.remove('d-none');
      }
    });
  }
});
