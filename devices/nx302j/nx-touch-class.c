#include <dlfcn.h>
#include <stdio.h>
#include <string.h>

struct udev_device;

extern const char *udev_device_get_syspath(struct udev_device *);

/*
 * The NX302J OmniVision driver advertises BTN_TOOL_FINGER alongside
 * ABS_MT_* axes.  libinput therefore classifies the panel as a touchpad
 * even though the kernel marks it INPUT_PROP_DIRECT.  Present this one
 * input as a touchscreen so Cage/WPE receive direct touch events.
 */
const char *udev_device_get_property_value(struct udev_device *dev,
                                           const char *key)
{
	const char *(*original)(struct udev_device *, const char *);
	const char *syspath;
	char path[512];
	char name[64] = { 0 };
	FILE *file;

	original = dlsym(RTLD_NEXT, "udev_device_get_property_value");
	if (strcmp(key, "ID_INPUT_TOUCHPAD") != 0 &&
	    strcmp(key, "ID_INPUT_TOUCHSCREEN") != 0)
		return original(dev, key);

	syspath = udev_device_get_syspath(dev);
	if (syspath == NULL)
		return original(dev, key);

	if (snprintf(path, sizeof(path), "%s/%s", syspath,
		     strstr(syspath, "/event") != NULL ? "device/name" : "name")
	    >= (int)sizeof(path))
		return original(dev, key);

	file = fopen(path, "r");
	if (file == NULL)
		return original(dev, key);

	if (fgets(name, sizeof(name), file) != NULL &&
	    strcmp(name, "omnivision_tcm_touch\n") == 0) {
		fclose(file);
		return strcmp(key, "ID_INPUT_TOUCHSCREEN") == 0 ? "1" : "0";
	}

	fclose(file);
	return original(dev, key);
}
